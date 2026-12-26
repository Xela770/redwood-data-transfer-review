"""Build the keyword index over every company document. No GPU, no paid calls.
Usage: python scripts/build_company_index.py"""
import os
import sqlite3
import sys
import time
from multiprocessing import Pool
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from transfer_review import config
from transfer_review.documents import as_text


def load(path):
    rel = Path(path).relative_to(config.COMPANY_ROOT).as_posix()[:-5]
    try:
        title, text = as_text(Path(path).read_text(encoding="utf-8"))
    except (ValueError, UnicodeDecodeError) as e:
        return rel, None, str(e)
    return rel, title, text


def main():
    t0 = time.time()
    paths = [os.path.join(d, f) for d, _, fs in os.walk(config.COMPANY_ROOT) for f in fs if f.endswith(".json")]
    if not paths:
        sys.exit(f"No documents under {config.COMPANY_ROOT}. Set RTR_COMPANY_DOCS.")
    config.DATA.mkdir(parents=True, exist_ok=True)
    tmp = config.COMPANY_INDEX.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA cache_size=-400000;"
                     "CREATE TABLE names(rowid INTEGER PRIMARY KEY, doc_id TEXT, source TEXT, title TEXT);"
                     "CREATE VIRTUAL TABLE docs USING fts5(title, body, content='', tokenize='porter unicode61');")
    bad = n = 0
    with Pool(max(1, (os.cpu_count() or 2) - 1)) as pool:
        for rel, title, text in pool.imap(load, sorted(paths), chunksize=400):
            if title is None:
                bad += 1
                print("skipped", rel, text)
                continue
            n += 1
            db.execute("INSERT INTO names VALUES(?,?,?,?)", (n, rel, rel.split("/")[0], title))
            db.execute("INSERT INTO docs(rowid,title,body) VALUES(?,?,?)", (n, title + " " + rel.rsplit("/", 1)[-1], text))
    db.execute("CREATE INDEX by_id ON names(doc_id)")
    db.commit()
    db.close()
    os.replace(tmp, config.COMPANY_INDEX)
    print(f"{n} documents indexed, {bad} skipped, {time.time() - t0:.0f}s, {config.COMPANY_INDEX.stat().st_size / 1e9:.2f} GB")


if __name__ == "__main__":
    main()
