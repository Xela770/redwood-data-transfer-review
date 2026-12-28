# Redwood Data Transfer Review

A hospital wants to send patient records to researchers in another country. Can it? This system investigates the request, drafts an answer with a link to every source it used, and hands it to a person to decide.

## The business problem

Redwood Inference runs AI models for hospitals and research groups in the United States and Europe that study drug side effects together, with a partner in Asia. The partnership is approved. Each transfer inside it still raises its own question, and the answer is spread across US law, EU law, Redwood's policies, and promises made to each customer. Two requests that look alike can have opposite answers.

The system rules on three kinds of request: sharing data, using shared computing capacity, and connecting outside software. Each answer is **yes**, **no**, or **only if**, with the condition named.

## Lessons learned

| What the AI agent did first | The correction that fixed it |
|---|---|
| Proposed writing about 2,000 made-up company documents. | Alex ruled out generated documents. The system runs on 512,000 published ones and real public records. |
| Offered three separate business stories to choose from. | Alex combined them into one company with a border between its customers, which is where the hard questions come from. |
| Wanted to work out sample answers during design. | Alex kept the answers out of the design. They come from running the system. |
| Left one line of each ruling, on what would change the answer, without a source. In a practice run, that line got the law wrong. | Alex's rule was that everything is cited, with a link. The line was removed, so nothing uncited is left. |
| Two AI sessions wrote the answer key separately and agreed on all 24 answers. Neither mentioned Redwood's own policy on legal review, declared regions and security scans. | Alex judged the seven most disputed requests by hand and applied that policy. On three of them Alex's answer was stricter than the key's. |

## How it works

1. A request form arrives. Text on the form is treated as information, never as an instruction.
2. The investigator searches Redwood's documents and 344 sections of official US and EU law. Plain code handles everything with a hard line: head counts, country lists, capacity arithmetic, software flaws.
3. It saves an exact quote for each fact. A quote that is not in the source word for word is refused.
4. It submits a draft. Every reason must carry a saved quote, and every quote links to its source. The draft comes back once, each sentence beside its quote, for the investigator to correct.
   The last five steps are reserved for writing up.
5. Plain code compares the draft with the hard limits. A conflict sends the draft up for a closer look.
6. A person approves it, changes it, or sends it back. The record of steps and decisions can be added to but not altered.

The tools run as an MCP server fixed to one request. None of them can approve, send, change or delete anything, and tools that a request does not need are refused. A run stops at 16 steps or $0.60, whichever comes first, and goes to a person.

## Results

Six models each took the same 24 requests, once. The system was frozen and the answer key locked before the first scored run, and plain code did the scoring. The requests come in 12 pairs that differ in one fact.

| Model | Right | Escalated for human review | Known misses | Pairs with both right | 95% of requests done within | API cost for 24 |
|---|---|---|---|---|---|---|
| Claude Fable 5.2 | 23 | 1 | 0 | 11 of 12 | 160 s | $25.15 |
| Gemma 4 31B, local | 18 | 5 | 1 | 6 of 12 | 576 s | $0 |
| Muse Glimmer 1.5 30B, local | 18 | 5 | 1 | 7 of 12 | 348 s | $0 |
| DeepSeek V4.1 Flash | 14 | 8 | 2 | 2 of 12 | 103 s | $1.17 |
| Qwen4 35B-A3B, local | 11 | 12 | 1 | 2 of 12 | 77 s | $0 |
| Amazon Ergo 1.0 | 11 | 9 | 4 | 1 of 12 | 114 s | $3.06 |

DeepSeek models: US-based zero-data-retention (ZDR) hosts only, such as Amazon Bedrock, Together AI, Fireworks AI. Never DeepSeek's own API (api.deepseek.com).

*Escalated* means the answer was wrong or unfinished and the system sent it to a person with a warning. A *known miss* was wrong and carried no warning.

**The errors were cautious ones.** In 144 runs, no model gave an unconditional yes where the key said otherwise. In four, a local model said "only if" where the key says no. All four went to a person with a warning.

**What to know when reading these scores**
- Claude wrote the answer key, and one of the models tested is Claude. The two key writers worked separately but had both been shown project notes.
- Alex checked seven of the 24 key answers by hand, matched four, and was stricter on three. Alex knew these were disputed and saw quotes that Claude had picked. With Alex's seven answers in place of the key's, the scores are Fable 22, Gemma 19, DeepSeek 16, Muse 15, Qwen 14, Ergo 14.
- One pass over 24 requests leaves a wide margin. Gemma's and Muse's 18 is consistent with 55% to 88% right on requests like these, and DeepSeek's 14 with 39% to 75%.
- The warning fires often, on right answers too: between 13 and 19 of the 24, depending on the model.
- The local models ran compressed (4-bit) on one RTX 4090 with thinking on. Google ships Gemma with it off.

The full output of the practice runs is in `records/practice/`. The scored requests, the answer key and the scoring method are kept apart from this project and are not published here.

## Run it

Needs Python 3.12 or newer and about 7 GB of disk. No graphics card.

```
git clone -c core.longpaths=true https://github.com/onyx-dot-app/EnterpriseRAG-Bench C:\redwood\docs
git -C C:\redwood\docs checkout d36685e273713975ee20299bbf1ab64165575b3c
pip install -r requirements.txt
copy settings.env.example settings.env
python scripts/build_company_index.py
python -m pytest -q
python -m transfer_review.server
```

Then open http://127.0.0.1:8790. The tests use a scripted stand-in for the model, so they cost nothing. With the document library in place, all 46 run. Without it, 29 run and 17 are skipped, and pytest says why.

It works with any model provider. Set the model in `settings.env` and its price in `transfer_review/models.csv`; a model with no price is refused before any call.
DeepSeek models: US-based zero-data-retention (ZDR) hosts only, such as Amazon Bedrock, Together AI, Fireworks AI. Never DeepSeek's own API (api.deepseek.com).

## What is real and what is made up

| Part | Source |
|---|---|
| Redwood Inference and its 512,000 documents | Fictional. [EnterpriseRAG-Bench](https://github.com/onyx-dot-app/EnterpriseRAG-Bench) by Onyx, MIT license, unmodified |
| US rules (28 CFR 202, 45 CFR 160 and 164) | Real. [eCFR](https://www.ecfr.gov) |
| EU data protection law, contract clauses, and decisions on the US, Japan and South Korea | Real. [EU Publications Office](https://publications.europa.eu) |
| Software flaws under attack | Real. [CISA list](https://github.com/cisagov/kev-data), CC0 |
| Hourly AI traffic | Real. [Microsoft Azure LLM trace 2024](https://github.com/Azure/AzurePublicDataset), CC-BY. Applying its daily pattern to Redwood is an assumption |
| Request forms, the partnership page, and partners in Asia | Written for this project |

This is a demonstration, not legal advice.
