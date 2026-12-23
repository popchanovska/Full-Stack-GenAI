# Retrieval

`retrieval.py` embeds documentation queries with BAAI's retrieval instruction
and issue-to-issue queries without it. BAAI's note on the v1.5 models is that
dropping the prefix costs only "a slight degradation" — a claim about their
benchmarks, not about FastAPI's documentation. This is that claim measured
here.

**Short version: on this corpus the prefix makes no measurable difference, and
the changelog costs more retrieval quality than the prefix could ever win
back.**

## Method

Ground truth is taken from the corpus rather than hand-labelled, because a
label invented for the occasion measures whoever invented it.

| Probe | Query | Correct answer |
|---|---|---|
| Documentation, asymmetric | an issue whose body links to a FastAPI docs page | the page it cites |
| Similar issues, symmetric | an issue whose body references another ingested issue | that issue |

The link or reference is stripped out of the query before embedding. Left in,
the path words in a docs URL and the issue number itself would hand over the
answer that retrieval is supposed to find unaided. Queries are the issue's
title and body trimmed to a chunk's character budget and carrying the same
`Issue #N:` header `chunk_issue` puts on stored chunks, so the symmetric
comparison really is like against like. An issue citing several pages counts
as solved if any of them is retrieved. The issue being queried is excluded
from issue searches, as `find_similar_issues` does in production.

Corpus as measured: `fastapi/fastapi`, 159 documents in 3199 chunks and 302
issues in 1166 chunks, embedded with `BAAI/bge-small-en-v1.5`.

```bash
cd apps/ai && uv run python scripts/measure_query_prefix.py
```

That now reports the second table below, because the ingest has since stopped
taking the changelog — the corpus it reads is 158 documents in 1603 chunks.
**The first table can no longer be reproduced from a fresh ingest**; it needs
`release-notes.md` taken out of `EXCLUDED_DOCS` in `ingest.py` and the
documents re-ingested. `--exclude-doc` removes a source from the search, so it
can narrow a corpus but never widen one.

## Documentation, asymmetric

36 labelled queries, searching all 159 documents, changelog included:

| | R@1 | R@5 | MRR |
|---|---|---|---|
| instructed | 0.139 | 0.389 | 0.234 |
| plain | 0.194 | 0.389 | 0.266 |
| difference | −0.056 | ±0.000 | −0.032 |

35 labelled queries, with `release-notes.md` out of the corpus — one query's
only cited page *was* the changelog, which makes it unanswerable rather than
hard, so it drops out. **This is what the ingest produces now:**

| | R@1 | R@5 | MRR |
|---|---|---|---|
| instructed | 0.229 | 0.400 | 0.287 |
| plain | 0.229 | 0.400 | 0.289 |
| difference | ±0.000 | ±0.000 | −0.002 |

### What this says about the prefix

Nothing either way, which is itself the finding. With the changelog excluded,
the two variants retrieve the same pages at rank 1 and in the top 5, and the
MRR gap is 0.002. The apparent 0.056 gap in the first table is two queries out
of thirty-six — noise at this sample size, not a result.

So the default stays as it is: instructed for documentation, plain for issues.
Not because it was shown to be better here, but because it costs nothing, it
is how the model was trained, and stored chunks carry no prefix either way, so
changing it later never requires a re-ingest. What this measurement rules out
is the idea that the prefix is doing meaningful work on a corpus this size.
Anyone tempted to tune it should spend the effort on the chunk that follows.

### What this says about the changelog

`docs/en/docs/release-notes.md` is **1596 of 3199 document chunks — half the
documentation corpus by chunk count, from one file.** It is a changelog that
quotes every merged pull request, so it reads like an issue and competes with
real documentation for every issue-shaped query.

Excluding it lifts R@1 from 0.139 to 0.229 for instructed queries, a 65%
relative improvement, for a corpus that is otherwise unchanged. It is the
largest single effect measured here, and it is not about the prefix at all.

**Acted on.** The ingest now skips it — see `EXCLUDED_DOCS` in `ingest.py` and
the corpus-documents row in CLAUDE.md's settled decisions. A run also clears
whatever chunks an earlier ingest stored for it, because `replace_chunks` only
prunes within a source: without that, excluding a document would take effect
only on a database that had never been ingested, which is the opposite of
where it matters. Applied to the development corpus it cleared 1596 chunks,
and re-measuring the cleaned corpus reproduced the second table exactly.

## Similar issues, symmetric

| | R@1 | R@5 | MRR |
|---|---|---|---|
| instructed | 0.667 | 0.667 | 0.667 |
| plain | 0.667 | 0.667 | 0.667 |

**Six queries. Draw nothing from this.** A reference only becomes a labelled
pair when the issue it points at is itself ingested, and 302 issues out of the
3565 the search endpoint can reach means most references point outside the
slice. Identical numbers across both variants on six queries say that no
ranking changed, not that the prefix is irrelevant.

Duplicate detection is measured properly on day 9, where the `duplicate` label
across the full corpus gives real ground truth. This probe exists so the
symmetric case is not silently left out.

## Limits

- **"Related" is not "relevant".** A page is counted correct only if it is the
  page the issue author happened to link. A better page may well be retrieved
  and scored wrong, so these numbers are a floor rather than retrieval
  quality.
- **Issues that cite documentation are not typical issues.** They skew toward
  documentation complaints, which is the easiest kind of query there is.
- **R@5 of 0.400 is modest** and mostly reflects the two points above rather
  than the embedding model.
- **Small samples.** 36 and 6 queries. A difference below roughly 0.1 in these
  tables is not a difference.
- HNSW recall is not isolated from embedding quality; a miss here could in
  principle be the index rather than the vector, though on 4365 chunks the
  planner generally scans anyway.
