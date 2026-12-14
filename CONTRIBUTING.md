# Contributing

Use Python 3.11+ with SQLite FTS5 and a clean checkout. Keep working notes, virtual environments, build outputs and local configuration outside the tree. Use fictional examples and compact tests that demonstrate a behavior change.

```sh
python -I -S -B -m unittest discover -s tests -v
python -I -S -B tools/release.py
python -I -S -B tools/release.py --zip ../review.zip
```

The release tool reads an explicit file list. It rejects extra paths, links, missing files and a short list of sensitive patterns. Review every change manually, including filenames, metadata, examples, embedded URLs, author details and the complete Git history. Ignore rules and automated pattern checks are supplemental safeguards. The exported ZIP contains only the listed files and uses fixed timestamps. Build wheels from a fresh extraction.

Keep matching and ranking in `src/notepass/_core/`. Adapters can restrict the input documents and format the output. Downstream hosts should pin the exact revision and module hashes, then verify those bytes before use. Do not edit installed copies. Changes to a shared module need tests for both the public behavior and the downstream contract.
