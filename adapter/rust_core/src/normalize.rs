//! Converts one raw text value to one standard form. No I/O, no state.

use rust_decimal::Decimal;
use std::str::FromStr;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Bad {
    Date,
    Number,
    /// "1.234" as money can be 1234 or 1.234. We do not guess.
    AmbiguousNumber,
}

// ---------- dates ----------

/// A date as the integer YYYYMMDD. It sorts in date order.
pub type Ymd = u32;

fn valid_ymd(y: u32, m: u32, d: u32) -> Option<Ymd> {
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let last = match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 if leap => 29,
        2 => 28,
        _ => return None,
    };
    ((1950..=2100).contains(&y) && (1..=last).contains(&d)).then_some(y * 10_000 + m * 100 + d)
}

/// Accepts YYYYMMDD, YYYY-MM-DD, DD.MM.YYYY and DD/MM/YYYY.
/// Returns the date and the name of the format that matched.
pub fn date(raw: &str) -> Result<(Ymd, &'static str), Bad> {
    let b = raw.as_bytes();
    let num = |r: std::ops::Range<usize>| -> Option<u32> {
        b[r].iter().try_fold(0u32, |a, c| c.is_ascii_digit().then(|| a * 10 + u32::from(c - b'0')))
    };
    let (y, m, d, name) = match b.len() {
        8 => (num(0..4), num(4..6), num(6..8), "YYYYMMDD"),
        10 if b[4] == b'-' && b[7] == b'-' => (num(0..4), num(5..7), num(8..10), "YYYY-MM-DD"),
        10 if b[2] == b'.' && b[5] == b'.' => (num(6..10), num(3..5), num(0..2), "DD.MM.YYYY"),
        10 if b[2] == b'/' && b[5] == b'/' => (num(6..10), num(3..5), num(0..2), "DD/MM/YYYY"),
        _ => return Err(Bad::Date),
    };
    match (y, m, d) {
        (Some(y), Some(m), Some(d)) => valid_ymd(y, m, d).map(|v| (v, name)).ok_or(Bad::Date),
        _ => Err(Bad::Date),
    }
}

pub fn iso(v: Ymd) -> String {
    format!("{:04}-{:02}-{:02}", v / 10_000, v / 100 % 100, v % 100)
}

// ---------- numbers ----------

fn grouped(int: &str, sep: char) -> Option<String> {
    let mut parts = int.split(sep);
    let head = parts.next()?;
    if head.is_empty() || head.len() > 3 {
        return None;
    }
    let mut out = String::from(head);
    for p in parts {
        if p.len() != 3 {
            return None;
        }
        out.push_str(p);
    }
    Some(out)
}

/// Reads 1234.56, 1234,56, 1.234,56 and 1,234.56.
/// `money` turns on the check for ambiguous thousands separators.
pub fn number(raw: &str, money: bool) -> Result<Decimal, Bad> {
    let mut s: String = raw.chars().filter(|c| !c.is_whitespace()).collect();
    if money {
        for unit in ["TL", "TRY", "₺"] {
            if let Some(rest) = s.strip_suffix(unit).or_else(|| s.strip_prefix(unit)) {
                s = rest.to_string();
                break;
            }
        }
    }
    let (neg, body) = match s.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, s.as_str()),
    };
    if body.is_empty() || !body.chars().all(|c| c.is_ascii_digit() || c == '.' || c == ',') {
        return Err(Bad::Number);
    }
    let (dots, commas) = (body.matches('.').count(), body.matches(',').count());
    let plain = match (dots, commas) {
        (0, 0) => body.to_string(),
        (1, 0) | (0, 1) => {
            let (int, frac) = body.split_once(['.', ',']).expect("one separator");
            if int.is_empty() || frac.is_empty() {
                return Err(Bad::Number);
            }
            if money && frac.len() == 3 && int.len() <= 3 && int != "0" {
                return Err(Bad::AmbiguousNumber);
            }
            format!("{int}.{frac}")
        }
        (_, 0) => grouped(body, '.').ok_or(Bad::Number)?,
        (0, _) => grouped(body, ',').ok_or(Bad::Number)?,
        _ => {
            // Both separators: the last one is the decimal separator.
            let at = body.rfind(['.', ',']).expect("has separators");
            let thousands = if body.as_bytes()[at] == b'.' { ',' } else { '.' };
            let frac = &body[at + 1..];
            if frac.is_empty() || !frac.bytes().all(|c| c.is_ascii_digit()) {
                return Err(Bad::Number);
            }
            format!("{}.{frac}", grouped(&body[..at], thousands).ok_or(Bad::Number)?)
        }
    };
    let v = Decimal::from_str(&plain).map_err(|_| Bad::Number)?;
    Ok(if neg { -v } else { v })
}

// ---------- rates ----------

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum RateUnit {
    Percent,
    Bps,
    /// No unit in the text. The unit is decided for the whole column.
    Bare,
}

pub fn rate_parts(raw: &str) -> Result<(Decimal, RateUnit), Bad> {
    let s = raw.trim();
    let lower = s.to_ascii_lowercase();
    if let Some(n) = s.strip_suffix('%').or_else(|| s.strip_prefix('%')) {
        return Ok((number(n, false)?, RateUnit::Percent));
    }
    if let Some(n) = lower.strip_suffix("bps").or_else(|| lower.strip_suffix("bp")) {
        return Ok((number(n, false)?, RateUnit::Bps));
    }
    Ok((number(s, false)?, RateUnit::Bare))
}

pub fn rate(raw: &str, bare_is_percent: bool) -> Result<(Decimal, RateUnit), Bad> {
    let (v, unit) = rate_parts(raw)?;
    let out = match unit {
        RateUnit::Percent => v / Decimal::ONE_HUNDRED,
        RateUnit::Bps => v / Decimal::from(10_000),
        RateUnit::Bare if bare_is_percent => v / Decimal::ONE_HUNDRED,
        RateUnit::Bare => v,
    };
    Ok((out, unit))
}

// ---------- categories ----------

/// Lower case without Turkish letters, so that "KAPALI", "Kapalı" and "kapali" are equal.
pub fn category_key(raw: &str) -> String {
    raw.trim()
        .chars()
        .filter_map(|c| match c {
            'İ' | 'I' | 'ı' => Some('i'),
            'Ş' | 'ş' => Some('s'),
            'Ç' | 'ç' => Some('c'),
            'Ğ' | 'ğ' => Some('g'),
            'Ü' | 'ü' => Some('u'),
            'Ö' | 'ö' => Some('o'),
            '\u{307}' => None,
            c => c.to_lowercase().next(),
        })
        .collect()
}

pub fn status(key: &str) -> Option<&'static str> {
    Some(match key {
        "a" | "aktif" | "active" | "acik" | "open" => "ACTIVE",
        "k" | "kapali" | "paid" | "odendi" => "CLOSED",
        "takip" | "temerrut" | "default" | "defaulted" => "DEFAULTED",
        _ => return None,
    })
}

pub fn yes_no(key: &str) -> Option<bool> {
    Some(match key {
        "e" | "evet" | "yes" | "y" | "true" | "1" => true,
        "h" | "hayir" | "no" | "n" | "false" | "0" => false,
        _ => return None,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn d(s: &str) -> Decimal {
        Decimal::from_str(s).unwrap()
    }

    #[test]
    fn three_date_formats_give_one_result() {
        for raw in ["20240115", "15.01.2024", "2024-01-15", "15/01/2024"] {
            assert_eq!(iso(date(raw).unwrap().0), "2024-01-15", "{raw}");
        }
    }

    #[test]
    fn impossible_dates_are_rejected() {
        for raw in ["20230229", "2024-13-01", "31.04.2024", "2024011", "abcdefgh", "0000-00-00", "15-01-2024", "2024é115"] {
            assert_eq!(date(raw), Err(Bad::Date), "{raw}");
        }
        assert!(date("20240229").is_ok());
    }

    #[test]
    fn decimal_and_thousands_separators() {
        for (raw, want) in [
            ("1234.56", "1234.56"),
            ("1234,56", "1234.56"),
            ("1.234,56", "1234.56"),
            ("1,234.56", "1234.56"),
            ("1.234.567", "1234567"),
            ("12 500 TL", "12500"),
            ("-5", "-5"),
            ("0.125", "0.125"),
        ] {
            assert_eq!(number(raw, true).unwrap(), d(want), "{raw}");
        }
    }

    #[test]
    fn ambiguous_money_is_not_guessed() {
        assert_eq!(number("1.234", true), Err(Bad::AmbiguousNumber));
        assert_eq!(number("1,234", true), Err(Bad::AmbiguousNumber));
        assert_eq!(number("0.0217", false).unwrap(), d("0.0217"));
    }

    #[test]
    fn broken_numbers_are_rejected() {
        for raw in ["", "abc", "NaN", "1e5", "1.2.3", "1,23,456", "--1", ".", "1.", "12.34.567,8,9"] {
            assert!(number(raw, true).is_err(), "{raw}");
        }
    }

    #[test]
    fn three_rate_notations_give_one_result() {
        assert_eq!(rate("18.5%", false).unwrap().0, d("0.185"));
        assert_eq!(rate("%18,5", false).unwrap().0, d("0.185"));
        assert_eq!(rate("0.185", false).unwrap().0, d("0.185"));
        assert_eq!(rate("1850 bps", false).unwrap().0, d("0.185"));
        assert_eq!(rate("18.5", true).unwrap().0, d("0.185"));
    }

    #[test]
    fn closed_spellings_give_one_code() {
        for raw in ["K", "k ", "Kapalı", "KAPALI", "Paid", "PAID"] {
            assert_eq!(status(&category_key(raw)), Some("CLOSED"), "{raw}");
        }
        assert_eq!(status(&category_key("KPL")), None);
    }
}
