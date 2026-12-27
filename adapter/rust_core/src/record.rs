//! Reads newline-delimited JSON (plain or gzip) one line at a time.

use flate2::bufread::MultiGzDecoder;
use rustc_hash::FxHashMap;
use serde::de::{self, DeserializeSeed, Deserializer, IgnoredAny, MapAccess, Visitor};
use std::borrow::Cow;
use std::fmt;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Read};
use std::path::Path;

use crate::schema::Field;

/// One loan row is below 1 KB. A longer line means a broken file.
const MAX_LINE: u64 = 1 << 20;

pub struct Lines {
    reader: Box<dyn BufRead>,
    buf: Vec<u8>,
    pub row: u64,
}

impl Lines {
    pub fn open(path: &Path) -> io::Result<Self> {
        let mut file = BufReader::with_capacity(1 << 20, File::open(path)?);
        let gzip = file.fill_buf()?.starts_with(&[0x1f, 0x8b]);
        let reader: Box<dyn BufRead> =
            if gzip { Box::new(BufReader::with_capacity(1 << 20, MultiGzDecoder::new(file))) } else { Box::new(file) };
        Ok(Self { reader, buf: Vec::with_capacity(2048), row: 0 })
    }

    /// Reuses one buffer, so memory use does not depend on the file size.
    pub fn next_line(&mut self) -> io::Result<Option<(u64, &[u8])>> {
        loop {
            self.buf.clear();
            let n = self.reader.by_ref().take(MAX_LINE + 1).read_until(b'\n', &mut self.buf)?;
            if n == 0 {
                return Ok(None);
            }
            if n as u64 > MAX_LINE {
                return Err(io::Error::new(io::ErrorKind::InvalidData, format!("row {} is longer than 1 MB", self.row + 1)));
            }
            if self.buf.iter().any(|b| !b.is_ascii_whitespace()) {
                self.row += 1;
                return Ok(Some((self.row, &self.buf)));
            }
        }
    }
}

pub struct Columns {
    index: FxHashMap<&'static str, usize>,
    width: usize,
}

impl Columns {
    pub fn new(schema: &'static [Field]) -> Self {
        let bank_columns = schema.iter().enumerate().filter(|(_, f)| !f.derived);
        Self { index: bank_columns.map(|(i, f)| (f.name, i)).collect(), width: schema.len() }
    }

    /// Compares the columns of one row with the schema: (missing, unknown).
    pub fn compare(&self, line: &[u8]) -> (Vec<&'static str>, Vec<String>) {
        let Ok(row) = serde_json::from_slice::<FxHashMap<String, IgnoredAny>>(line) else { return Default::default() };
        let mut missing: Vec<_> = self.index.keys().filter(|k| !row.contains_key(**k)).copied().collect();
        let mut unknown: Vec<_> = row.into_keys().filter(|k| !self.index.contains_key(k.as_str())).collect();
        missing.sort_unstable();
        unknown.sort_unstable();
        (missing, unknown)
    }

    /// Returns the values in schema order. Empty text and null become None.
    pub fn parse<'a>(&self, line: &'a [u8]) -> Result<Vec<Option<Cow<'a, str>>>, serde_json::Error> {
        let mut de = serde_json::Deserializer::from_slice(line);
        let row = RowSeed(self).deserialize(&mut de)?;
        de.end()?;
        Ok(row)
    }
}

struct RowSeed<'s>(&'s Columns);

impl<'de> DeserializeSeed<'de> for RowSeed<'_> {
    type Value = Vec<Option<Cow<'de, str>>>;
    fn deserialize<D: Deserializer<'de>>(self, d: D) -> Result<Self::Value, D::Error> {
        d.deserialize_map(self)
    }
}

impl<'de> Visitor<'de> for RowSeed<'_> {
    type Value = Vec<Option<Cow<'de, str>>>;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a JSON object")
    }
    fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
        let mut out = vec![None; self.0.width];
        while let Some(key) = map.next_key::<Cow<str>>()? {
            match self.0.index.get(key.as_ref()) {
                Some(&i) => out[i] = map.next_value_seed(CellSeed)?,
                None if key == "_extra" => return Err(de::Error::custom("the row has more values than columns")),
                None => {
                    map.next_value::<IgnoredAny>()?;
                }
            }
        }
        Ok(out)
    }
}

struct CellSeed;

impl<'de> DeserializeSeed<'de> for CellSeed {
    type Value = Option<Cow<'de, str>>;
    fn deserialize<D: Deserializer<'de>>(self, d: D) -> Result<Self::Value, D::Error> {
        d.deserialize_any(self)
    }
}

impl<'de> Visitor<'de> for CellSeed {
    type Value = Option<Cow<'de, str>>;
    fn expecting(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str("a text, a number, a boolean or null")
    }
    fn visit_borrowed_str<E: de::Error>(self, v: &'de str) -> Result<Self::Value, E> {
        let t = v.trim();
        Ok((!t.is_empty()).then_some(Cow::Borrowed(t)))
    }
    fn visit_str<E: de::Error>(self, v: &str) -> Result<Self::Value, E> {
        let t = v.trim();
        Ok((!t.is_empty()).then(|| Cow::Owned(t.to_string())))
    }
    fn visit_u64<E>(self, v: u64) -> Result<Self::Value, E> {
        Ok(Some(Cow::Owned(v.to_string())))
    }
    fn visit_i64<E>(self, v: i64) -> Result<Self::Value, E> {
        Ok(Some(Cow::Owned(v.to_string())))
    }
    fn visit_f64<E>(self, v: f64) -> Result<Self::Value, E> {
        Ok(Some(Cow::Owned(v.to_string())))
    }
    fn visit_bool<E>(self, v: bool) -> Result<Self::Value, E> {
        Ok(Some(Cow::Owned(v.to_string())))
    }
    fn visit_unit<E>(self) -> Result<Self::Value, E> {
        Ok(None)
    }
}
