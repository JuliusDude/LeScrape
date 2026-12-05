# Capture mode validation · 5 December 2026

Complete and hearing-only capture passed for the three cases tested. Final-only
capture partially passed. Use complete mode when judgment PDFs are essential
until the classification issue below is resolved.

## Method and results

On Windows with Python 3.11, we ran three sequential dashboard searches for
disposed original suits in Bengaluru City Civil Court with the 2023 year filter.
Each used one manual CAPTCHA, a ceiling of one request per second and a fresh
directory. Each search retained 5,158 index rows. The limit applied to detailed
capture, which covered the same three CNRs in the same order. All three had
2022 filing dates and 2023 registration dates despite the filing-year label.

| Measurement | Complete | Hearings | Final |
|---|---:|---:|---:|
| Saved cases | 3 | 3 | 3 |
| Dashboard seconds including manual input | 297.51 | 320.01 | 57.08 |
| Capture seconds after limit selection | 141.70 | 115.00 | 4.63 |
| Requests returning responses | 147 | 112 | 9 |
| Transport warnings and retries | 1 | 1 | 2 |
| Hearing detail requests | 103 | 103 | 0 |
| Document lookups / PDF downloads | 16 / 16 | 0 / 0 | 0 / 0 |
| Acknowledgements | 3 | 0 | 0 |
| Logical SQLite bytes | 1875968 | 1732608 | 1347584 |
| Directory bytes including SQLite sidecars at inspection | 3862146 | 1943151 | 1407195 |

There were no stored errors or portal blocks. Failed connections are counted
separately from responses. Exact CAPTCHA wait and wire traffic were unmeasured.
Hearing mode saved 35 requests (23.8%) and matched all 103 proceedings
(23, 24 and 56 by case), seven party records and three act records exactly.
The 16 complete PDFs matched their hashes, page counts and extracted text.
No interim application or OCR-required scan was present.

## Final document limitation

The three cases had one, two and two final-section links respectively. All five
had accessibility labels beginning with “Interim Orders”. In V2/parsers.py,
classify_order treats the category and section conflict as uncertain. The
pipeline kept metadata for those five, excluded 11 interim-section links and
downloaded nothing. Two complete PDFs had explicit judgment headings (11 and
19 pages). The other links described two decrees and a settlement order.
The dashboard completion count measures saved cases. Check document status
before interpreting that count. A future regression fixture should distinguish
explicit judgment links from decrees and generic orders under conflicting labels.
Positive final-only downloads remain unverified live.

## Compatibility and repeatable checks

The original comprehensive workflow remains the default. Specialized modes
select stages before follow-up requests, record coverage and omit unrelated
export tables. Resume with the original scope. See the [CLI](../V2/README.md)
and [dashboard](../webapp/README.md) guides. Original source was inspected
without a separate pre-change live run.

SQLite integrity checks passed. JSON indexes, nine HTML case responses and
analysis sheet counts were checked. Specialized workbook and CSV rows matched.
Excel removed control characters in 14 complete order texts. In an in-memory
library the complete run published three records and both specialized runs
left those snapshots unchanged. Hashes matched for all 16 prior files and
31 complete-run files. Keep SQLite sidecars with live databases.

Run `python -m unittest V2.tests.test_scrape_modes` from the repository root.
All seven synthetic tests passed. An isolated production dashboard build passed
with existing local dependencies. An earlier full offline run had 342 passes,
3 failures and 114 errors, including missing private fixtures and timing issues.
The focused checks do not establish full-suite parity. Keep all live artifacts
outside version control.
