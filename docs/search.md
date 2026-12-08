# Plain-word search

`rulegate check --describe "wipe the build output and then push"` finds the action kind for each step from full-text and vector search on the kinds' descriptions, run in one Cypher statement and fused by reciprocal rank, then decides it like a command. Vectors come from hashing words and their three-letter pieces, with no model or key. With `pip install -e ".[meaning]"`, a third search runs in the same statement on vectors from [BAAI/bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5), a local 67 MB model that `rulegate init` downloads once. A description that is itself a command, such as `rm -rf build/`, is read as a command first.

## Results

`python -m bench.search` asks whether the right action kind is in the top three (the plan asks for 95%).

| List | Descriptions | Runs | Top three | First |
|---|---|---|---|---|
| `bench/blind/descriptions-2.json`, blind, with the local text model | 120 | 1 (2026-12-06, on a Mac; `bench/search_results.json`) | 95.0% | 85.8% |
| `bench/blind/descriptions.json`, blind, words only | | 1st run | 84.9% | 69.8% |
| `bench/blind/descriptions.json`, blind, with the local text model | | 2nd run | 90.6% | 77.4% |
| `examples/search/descriptions.json`, the building list, words only | 200 | tuned on | 96.5% | |

The second blind list was written by a writer who saw only the kind ids and their meanings, and has not been opened while changing the code. The first blind list has been run twice, one more than a blind list should get, so it is kept only for the record. Search was tuned only on the building list.
