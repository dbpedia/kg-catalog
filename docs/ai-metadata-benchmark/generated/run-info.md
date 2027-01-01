# Run information

One row per generation. Raw model output was saved locally by the tester and
cleaned into `generated/<model-slug>/<kg-id>.yaml` before validation.

- **Model slug:** `chatgpt-free`, `gemini-free`, or `deepseek-free`.
- **Reported model label:** exact model/version shown in the UI. The tester did
  not record the UI label; `Free tier` is used here as a placeholder.
- **Browsing:** whether browsing was enabled. Not recorded by the tester. The
  outputs include current December 2026 content (for example, the dblp
  December 2026 release and DBpedia's 228 million entity figure), so browsing or
  current model knowledge was used.
- **Date:** UTC date of the run.
- **Notes:** formatting artifacts that had to be cleaned before validation.

| Model slug | Reported model label | Date (UTC) | KG | Browsing | Output file | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| chatgpt-free | Free tier (label not recorded) | 2026-12-22 | dbpedia-wikipedia-kg-all-languages | not recorded | generated/chatgpt-free/dbpedia-wikipedia-kg-all-languages.yaml | Raw paste had HTML entities and backslash escapes; cleaned |
| chatgpt-free | Free tier (label not recorded) | 2026-12-22 | dblp | not recorded | generated/chatgpt-free/dblp.yaml | Raw paste had HTML entities and backslash escapes; cleaned |
| chatgpt-free | Free tier (label not recorded) | 2026-12-22 | caligraph | not recorded | generated/chatgpt-free/caligraph.yaml | Raw paste had HTML entities and backslash escapes; cleaned |
| chatgpt-free | Free tier (label not recorded) | 2026-12-22 | chebi | not recorded | generated/chatgpt-free/chebi.yaml | Raw paste had HTML entities and backslash escapes; cleaned |
| chatgpt-free | Free tier (label not recorded) | 2026-12-22 | eobs-kg | not recorded | generated/chatgpt-free/eobs-kg.yaml | Raw paste had HTML entities and backslash escapes; cleaned |
| gemini-free | Free tier (label not recorded) | 2026-12-22 | dbpedia-wikipedia-kg-all-languages | not recorded | generated/gemini-free/dbpedia-wikipedia-kg-all-languages.yaml | Raw paste used Markdown links `[url](url)`; reduced to URLs |
| gemini-free | Free tier (label not recorded) | 2026-12-22 | dblp | not recorded | generated/gemini-free/dblp.yaml | Raw paste used Markdown links `[url](url)`; reduced to URLs |
| gemini-free | Free tier (label not recorded) | 2026-12-22 | caligraph | not recorded | generated/gemini-free/caligraph.yaml | Raw paste used Markdown links `[url](url)`; reduced to URLs |
| gemini-free | Free tier (label not recorded) | 2026-12-22 | chebi | not recorded | generated/gemini-free/chebi.yaml | Raw paste used Markdown links `[url](url)`; reduced to URLs |
| gemini-free | Free tier (label not recorded) | 2026-12-22 | eobs-kg | not recorded | generated/gemini-free/eobs-kg.yaml | Raw paste used Markdown links `[url](url)`; reduced to URLs |
| deepseek-free | Free tier (label not recorded) | 2026-12-22 | dbpedia-wikipedia-kg-all-languages | not recorded | generated/deepseek-free/dbpedia-wikipedia-kg-all-languages.yaml | No cleanup needed |
| deepseek-free | Free tier (label not recorded) | 2026-12-22 | dblp | not recorded | generated/deepseek-free/dblp.yaml | No cleanup needed |
| deepseek-free | Free tier (label not recorded) | 2026-12-22 | caligraph | not recorded | generated/deepseek-free/caligraph.yaml | No cleanup needed |
| deepseek-free | Free tier (label not recorded) | 2026-12-22 | chebi | not recorded | generated/deepseek-free/chebi.yaml | No cleanup needed |
| deepseek-free | Free tier (label not recorded) | 2026-12-22 | eobs-kg | not recorded | generated/deepseek-free/eobs-kg.yaml | No cleanup needed |
