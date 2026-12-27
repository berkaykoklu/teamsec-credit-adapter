"""Makes a large pair of files from the sample files, for the 200 MB test.

usage: multiply_csv.py CREDITS.csv PAYMENTS.csv OUT_DIR TIMES
"""

import sys
from pathlib import Path


def multiply(source: Path, target: Path, times: int) -> None:
    """Copies the rows `times` times. Each copy has its own loan numbers."""
    with target.open("w", newline="") as out:
        for n in range(times):
            with source.open(newline="") as f:
                header = next(f)
                if n == 0:
                    out.write(header)
                for line in f:
                    out.write(line.replace("LOAN_", f"LOAN_{n:02}_", 1))


if __name__ == "__main__":
    credits, payments, out_dir, times = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
    out_dir.mkdir(parents=True, exist_ok=True)
    for path, name in ((credits, "credits.csv"), (payments, "payments.csv")):
        multiply(path, out_dir / name, times)
        print(out_dir / name, f"{(out_dir / name).stat().st_size / 1e6:.0f} MB")
