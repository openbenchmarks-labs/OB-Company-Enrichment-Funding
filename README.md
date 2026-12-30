# OB-Company-Enrichment (Funding)

Open, independent benchmark of company funding data APIs. Each provider gets a company and returns the company's latest funding round. The board scores the latest funding stage against a reviewed answer key.

**Live leaderboard:** [openbenchmarks.com/company-funding](https://openbenchmarks.com/company-funding) · **Public dataset:** [`openbenchmarks/OB-Company-Enrichment-Funding`](https://huggingface.co/datasets/openbenchmarks/OB-Company-Enrichment-Funding)

Published and maintained by **[OpenBenchmarks Labs](https://openbenchmarks.com)**.

## How it works

1. **Run.** Each provider is called once per company. Data APIs get the company domain. Research APIs get the same instruction and the same output schema (`harness/run_research.py`, `instruction()` and `OUTPUT_SCHEMA`). Every response is saved as one JSON file per company under `runs/raw/<provider>/`.
2. **Judge.** gpt-5.6-terra at medium reasoning effort compares each provider's latest stage with the answer key, 50 records per call (`judge/judge.py`). The rules are in the prompt: Series letters are strict, a fixed list of seed, private equity and crowdfunding labels are equivalent, Seed and Pre-Seed differ, a blank answer-key stage passes every answer, and for other stages an exactly equal date or amount also counts.
3. **Stale event check.** After the model, code turns a pass into a fail when the answer is an older round of the same stage (`stale_event()` in `judge/judge.py`): the key has a stage and a date, the answer's date is more than 365 days before the key's, and the answer's amount is not within 10% of the key's. An answer with no date, a partial date or a newer date is left as the model judged it. `python -m judge.recheck` applies this check to saved judgments without calling the model.
4. **Board.** Stage correct over every company in the cohort (`judge/board.py`).

Amount and date are not scored on their own. The model reads them only for rule 7, and the stale event check reads them only to reject an older round. Before the judge sees a provider's amount, `usd_amount()` reads it as US dollars ("9M", "$4.35M", "9000000 USD"); an amount written with another currency, such as "5M EUR", is passed as empty. The judge does not see the `currency` field of the answer or of the key, so a bare number in another currency is compared as it is.

## Providers

| Kind | Providers | Code |
|---|---|---|
| Data APIs | `fiber`, `predictleads`, `apollo`, `people-data-labs`, `ocean`, `explorium`, `company-enrich`, `fundable` | `harness/data_apis.py`, `harness/run_data_apis.py` |
| Research APIs | `exa`, `exa-instant`, `exa-agent`, `parallel`, `parallel-pro`, `firecrawl`, `firecrawl-spark-2`, `seltz-companies`, `seltz-news`, `seltz-search-web`, `epochal-search`, `nimble-lite`, `nimble-standard`, `nimble-agents-medium`, `nimble-agents-low` | `harness/run_research.py`, `harness/nimble*.py` |
| Batch APIs | `crustdata`, `zoominfo` | `harness/run_crustdata.py`, `harness/run_zoominfo.py` |

## Dataset

- `data/sample.csv`: the 10 public companies from Hugging Face, in the input format the runners read.
- The companies behind the published board stay private, so providers cannot train on them.

See [`data/README.md`](data/README.md) for the columns.

## Run it

```sh
uv venv && uv pip install -r requirements.txt
cp .env.example .env   # add the keys for the providers you run
```

Calls below are billed by each provider. `--dry-run` shows the plan and calls nothing.

```sh
.venv/bin/python -m harness.run_research exa --dry-run
.venv/bin/python -m harness.run_research exa
.venv/bin/python -m harness.run_data_apis --only apollo,fundable
.venv/bin/python -m harness.run_crustdata
.venv/bin/python -m harness.run_zoominfo --run      # needs the ZoomInfo gtm CLI
.venv/bin/python -m judge.judge                     # needs Azure OpenAI or OpenAI credentials
.venv/bin/python -m judge.board
.venv/bin/python -m judge.recheck --judgments-dir runs/judgments --output-dir runs/judgments-rechecked   # no model calls
.venv/bin/python -m unittest discover tests
```

### Latency

Run one setup at a time; use `--concurrency 1` for research APIs. HTTP workers
reuse connections and exclude measured connection setup from timing. Crustdata
time is per API batch, not per company.

Run `python -m harness.latency runs/raw` to summarize successful saved replies
without calling providers or changing scores. For Nimble Search, Seltz Search
Web and Epochal Search, use the saved search time, not the time our reader took to extract an
answer. For Exa Agent, Parallel Task, and Nimble Agents, use the vendor's
timestamps from job creation to completion, not our polling time. The report
keeps these measurements distinct from harness times. Firecrawl and ZoomInfo
do not have a vendor clock in the saved replies; their harness times are not
vendor-only. Older HTTP timings still include connection setup.

Latency pass, one setup after another, one company at a time, after an untimed
warm-up item per setup (that item is not counted): `python -m harness.latency
--run fiber,exa --input data/sample.csv --out runs/latency`. `--dry-run` prints
each runner command without calling anything. Writes `latency.md` and
`latency.json` under `--out`; `python -m harness.latency runs/latency --write`
rewrites them from saved replies. Crustdata and ZoomInfo batch many companies per
request, so the pass does not run them.

## Related benchmarks

- [OB-Company-Enrichment-Firmographics](https://github.com/openbenchmarks-labs/OB-Company-Enrichment-Firmographics): firmographic enrichment
- [OB-Company-News](https://github.com/openbenchmarks-labs/OB-Company-News): company news search
- [OB-Company-Search-Lookalikes](https://github.com/openbenchmarks-labs/OB-Company-Search-Lookalikes): company lookalike discovery
- [All OpenBenchmarks leaderboards](https://openbenchmarks.com)

## License

MIT. See [LICENSE](LICENSE).
