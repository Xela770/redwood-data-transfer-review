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

## How it works

1. A request form arrives. Text on the form is treated as information, never as an instruction.
2. The investigator searches Redwood's documents and 344 sections of official US and EU law. Plain code handles everything with a hard line: head counts, country lists, capacity arithmetic, software flaws.
3. It saves an exact quote for each fact. A quote that is not in the source word for word is refused.
4. It submits a draft. Every reason must carry a saved quote, and every quote links to its source. The draft comes back once, each sentence beside its quote, for the investigator to correct.
   The last five steps are reserved for writing up.
5. Plain code compares the draft with the hard limits. A conflict sends the draft up for a closer look.
6. A person approves it, changes it, or sends it back. The record of steps and decisions can be added to but not altered.

The tools run as an MCP server fixed to one request. None of them can approve, send, change or delete anything, and tools that a request does not need are refused. A run stops at 16 steps or $0.60, whichever comes first, and goes to a person.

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

Then open http://127.0.0.1:8790. The tests use a scripted stand-in for the model, so they cost nothing.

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
