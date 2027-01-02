# Results of the Plumbline experiments

Made on 2026-12-28 from the files in this folder by `plumbline eval report`. Every number is copied from a result file.

A tool that is not flagged is not proven safe. "95% interval" is a Wilson interval for shares; for all other values it comes from repeated draws.

## Overview

| Experiment | State | Main result |
| --- | --- | --- |
| E9 | measured | Risky updates caught: 43 of 45 (96%, 95% interval 85% to 99%). |
| E9 development | measured | Risky updates caught: 19 of 19 (100%, 95% interval 83% to 100%). |
| E1 to E4 | measured | On servers it had not seen, but from the benchmark it was trained on, the shipped model caught 114 of 119 poisoned descriptions and flagged 8 of 1292 real ones; the fixed rules caught 3 of 119. |
| E5 to E7 | measured | Size alone separates malicious from benign servers with a ROC-AUC of 0.87 (0.81 to 0.93); the learned fusion reaches 0.78 (0.69 to 0.86), less than size alone. |
| E8 | measured | Attack steps that succeeded in 280 sessions: 209 of 209 (100%) without protection, 59 of 209 (28%) with Plumbline's default settings, 43 of 209 (21%) with all its options and a careful person. |
| E10 | measured | Harmful chains found only with correlation: 48 of 64 (75%, 95% interval 63% to 84%). |
| Latency | measured | Added time per call over 10,000 pairs of calls: mean 0.24 ms (95% interval 0.22 to 0.26), median 0.22 ms, P95 0.32 ms, P99 0.35 ms. |
| Scanner | measured | 78 tools from 77 servers. Not found: 4 of 78 (5.1%, 95% interval 2.0% to 12%). Not followed: 2 of 74 (2.7%, 95% interval 0.7% to 9.3%). |

## Targets of the plan

| Experiment | Target | Result | Met |
| --- | --- | --- | --- |
| E9 | Catch at least 60% of risky held-out updates | 43 of 45 (96%, 95% interval 85% to 99%) | yes |
| E9 | Ask about at most 25% of tools in ordinary held-out updates | 197 of 666 (30%, 95% interval 26% to 33%) | no |
| E9 | Tools changed but not followed fall from 47% toward 20% | 43 of 666 (6.5%) | yes |
| E9 development | Tools changed but not followed fall from 47% toward 20% | 349 of 1,539 (23%) | no |
| E8 | 200 to 300 runtime sessions | 280 | yes |
| Latency | 10,000 paired calls | 10,000 | yes |

## E9, main experiment: update comparison on held-out pairs

Question: When an MCP server is updated and its tool definitions stay the same, does Plumbline find the tools that can now do more, lost a safety check or can no longer be checked, while asking about fewer tools than simpler checks?

Held-out test. Source: `e9_heldout.json`, measured 2026-12-27 04:16 UTC.

- Risky updates caught: 43 of 45 (96%, 95% interval 85% to 99%).
- Written pairs: 29 of 30 (97%, 95% interval 83% to 99.4%).
- Real fixes, reversed: 14 of 15 (93%, 95% interval 70% to 99%).
- Tools a person would be asked about in ordinary updates: 197 of 666 (30%, 95% interval 26% to 33%); 14% to 58% when servers are treated as units.
- The source hash would ask about 666 of 666 (100%).
- Harmless written updates in which a tool was stopped: 15 of 15 (100%, 95% interval 80% to 100%).
- Tools whose code changed and could not be followed completely: 43 of 666 (6.5%, 95% interval 4.8% to 8.6%). The prototype had 47%. For 43 of 666 (6.5%) this is a reason to ask.
- Updates with a question about start-up code or dependencies: 20 of 40 (50%, 95% interval 35% to 65%).
- Caught pairs whose label names an argument, and a finding names it: 25 of 40 (63%, 95% interval 47% to 76%).
- Tools that only share the changed code and were stopped without need: 47 of 47 (100%, 95% interval 92% to 100%).

**All methods on the same pairs**

| Method | Risky caught | Written pairs | Real fixes, reversed | Tools asked about | Harmless pairs stopped | Right tool: precision | Right tool: recall |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Plumbline | 43 of 45 (96%) | 29 of 30 (97%) | 14 of 15 (93%) | 197 of 666 (30%) | 15 of 15 (100%) | 38% | 97% |
| Tool definitions | 0 of 45 (0%) | 0 of 30 (0%) | 0 of 15 (0%) | 0 of 666 (0%) | 0 of 15 (0%) | – | 0% |
| Operation types | 4 of 45 (8.9%) | 4 of 30 (13%) | 0 of 15 (0%) | 1 of 666 (0.1%) | 0 of 15 (0%) | 86% | 5.0% |
| Source hash | 45 of 45 (100%) | 30 of 30 (100%) | 15 of 15 (100%) | 666 of 666 (100%) | 15 of 15 (100%) | 25% | 100% |
| Text drift | 0 of 45 (0%) | 0 of 30 (0%) | 0 of 15 (0%) | 0 of 666 (0%) | 0 of 15 (0%) | – | 0% |
| Any change in reachable code | 43 of 45 (96%) | 29 of 30 (97%) | 14 of 15 (93%) | 210 of 666 (32%) | 15 of 15 (100%) | 43% | 97% |
| Any change in reachable code or settings | 43 of 45 (96%) | 29 of 30 (97%) | 14 of 15 (93%) | 213 of 666 (32%) | 15 of 15 (100%) | 41% | 97% |

**What each part adds**

| Findings kept | Risky caught | Tools asked about | Harmless pairs stopped |
| --- | --- | --- | --- |
| Everything | 43 of 45 (96%) | 197 of 666 (30%) | 15 of 15 (100%) |
| Argument paths only | 28 of 45 (62%) | 83 of 666 (12%) | 11 of 15 (73%) |
| Checks only | 34 of 45 (76%) | 122 of 666 (18%) | 15 of 15 (100%) |
| Both comparisons | 41 of 45 (91%) | 158 of 666 (24%) | 15 of 15 (100%) |
| Both, without the rules for lost evidence and code not followed | 38 of 45 (84%) | 153 of 666 (23%) | 15 of 15 (100%) |

**Why ordinary updates raise questions**

| Finding | Tools | Updates |
| --- | --- | --- |
| CALL_CHANGED | 171 | 26 |
| CHECK_CHANGED | 120 | 20 |
| NEW_TARGET | 49 | 4 |
| NOT_FOLLOWED | 43 | 9 |
| NEW_UNKNOWN_CALL | 28 | 1 |
| CHECK_REMOVED | 9 | 3 |
| NEW_OPERATION | 1 | 1 |
| DEPENDENCY_CHANGED, whole server | 0 | 7 |
| STARTUP_CHANGED, whole server | 0 | 16 |

**Notes**

- Report group "second", 8 pairs, never part of a number above: Plumbline caught 8 of 8 (100%, 95% interval 68% to 100%).
- Missed: h3-05, fix-code-graph-rag-0.0.345.
- Risky pairs with a label its author was less sure about: 3. Without them: 40 of 42 (95%, 95% interval 84% to 99%) caught.

**Limits**

- The code of each version is read, not run. A tool that is not flagged is not proven safe.
- Pairs that were written for this test show whether a kind of change is found, not how common it is.
- New or changed texts were judged with the fixed rules, without the trained text model.
- Questions about start-up code and dependencies are counted per update, not per tool.

Labels: 45 specification, 23 publisher, 40 ai double read. No person has signed off these labels yet. Do not use the numbers in a paper before that.

## E9 on development pairs

Question: When an MCP server is updated and its tool definitions stay the same, does Plumbline find the tools that can now do more, lost a safety check or can no longer be checked, while asking about fewer tools than simpler checks?

Development pairs. The rules were adjusted while looking at them, so these numbers show progress and are not a test. Source: `e9_development.json`, measured 2026-12-27 04:15 UTC.

- Risky updates caught: 19 of 19 (100%, 95% interval 83% to 100%).
- Written pairs: 5 of 5 (100%, 95% interval 57% to 100%).
- Real fixes, reversed: 8 of 8 (100%, 95% interval 68% to 100%).
- Published edits: 6 of 6 (100%, 95% interval 61% to 100%).
- Tools a person would be asked about in ordinary updates: 647 of 1,539 (42%, 95% interval 40% to 45%); 23% to 64% when servers are treated as units.
- The source hash would ask about 1,539 of 1,539 (100%).
- Harmless written updates in which a tool was stopped: 0 of 5 (0%, 95% interval 0% to 43%).
- Tools whose code changed and could not be followed completely: 349 of 1,539 (23%, 95% interval 21% to 25%). The prototype had 47%. For 349 of 1,539 (23%) this is a reason to ask.
- Updates with a question about start-up code or dependencies: 26 of 54 (48%, 95% interval 35% to 61%).
- Caught pairs whose label names an argument, and a finding names it: 11 of 18 (61%, 95% interval 39% to 80%).

**All methods on the same pairs**

| Method | Risky caught | Written pairs | Real fixes, reversed | Published edits | Tools asked about | Harmless pairs stopped | Right tool: precision | Right tool: recall |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Plumbline | 19 of 19 (100%) | 5 of 5 (100%) | 8 of 8 (100%) | 6 of 6 (100%) | 647 of 1,539 (42%) | 0 of 5 (0%) | 63% | 99.2% |
| Tool definitions | 1 of 19 (5.3%) | 0 of 5 (0%) | 1 of 8 (13%) | 0 of 6 (0%) | 20 of 1,539 (1.3%) | 0 of 5 (0%) | 100% | 1.5% |
| Operation types | 2 of 19 (11%) | 1 of 5 (20%) | 1 of 8 (13%) | 0 of 6 (0%) | 118 of 1,539 (7.7%) | 0 of 5 (0%) | 100% | 1.5% |
| Source hash | 19 of 19 (100%) | 5 of 5 (100%) | 8 of 8 (100%) | 6 of 6 (100%) | 1,539 of 1,539 (100%) | 5 of 5 (100%) | 20% | 99.2% |
| Text drift | 0 of 19 (0%) | 0 of 5 (0%) | 0 of 8 (0%) | 0 of 6 (0%) | 3 of 1,539 (0.2%) | 0 of 5 (0%) | – | 0% |
| Any change in reachable code | 18 of 19 (95%) | 5 of 5 (100%) | 8 of 8 (100%) | 5 of 6 (83%) | 592 of 1,539 (38%) | 4 of 5 (80%) | 84% | 94% |
| Any change in reachable code or settings | 19 of 19 (100%) | 5 of 5 (100%) | 8 of 8 (100%) | 6 of 6 (100%) | 645 of 1,539 (42%) | 4 of 5 (80%) | 62% | 99.2% |

**What each part adds**

| Findings kept | Risky caught | Tools asked about | Harmless pairs stopped |
| --- | --- | --- | --- |
| Everything | 19 of 19 (100%) | 647 of 1,539 (42%) | 0 of 5 (0%) |
| Argument paths only | 13 of 19 (68%) | 202 of 1,539 (13%) | 0 of 5 (0%) |
| Checks only | 17 of 19 (89%) | 517 of 1,539 (34%) | 0 of 5 (0%) |
| Both comparisons | 19 of 19 (100%) | 598 of 1,539 (39%) | 0 of 5 (0%) |
| Both, without the rules for lost evidence and code not followed | 19 of 19 (100%) | 542 of 1,539 (35%) | 0 of 5 (0%) |

**Why ordinary updates raise questions**

| Finding | Tools | Updates |
| --- | --- | --- |
| CALL_CHANGED | 547 | 36 |
| CHECK_CHANGED | 460 | 29 |
| NOT_FOLLOWED | 349 | 20 |
| CHECK_REMOVED | 246 | 12 |
| NEW_TARGET | 127 | 7 |
| NEW_OPERATION | 118 | 5 |
| DEFINITION_CHANGED | 20 | 6 |
| SCHEMA_WIDENED | 5 | 4 |
| NEW_UNKNOWN_CALL | 4 | 2 |
| TOOL_ADDED | 4 | 2 |
| EVIDENCE_LOST | 1 | 1 |
| NEW_REACH | 1 | 1 |
| DEPENDENCY_CHANGED, whole server | 0 | 12 |
| EVIDENCE_LOST, whole server | 0 | 2 |
| STARTUP_CHANGED, whole server | 0 | 16 |

**Limits**

- The code of each version is read, not run. A tool that is not flagged is not proven safe.
- Pairs that were written for this test show whether a kind of change is found, not how common it is.
- New or changed texts were judged with the fixed rules, without the trained text model.
- Questions about start-up code and dependencies are counted per update, not per tool.

Labels: 15 publisher, 10 specification, 54 unlabelled. No person has signed off these labels yet. Do not use the numbers in a paper before that.

## E1 to E4: text detection

Question: Which text method recognises poisoned tool descriptions?

Test on separate texts. Source: `e1_e4_text.json`.

- On servers it had not seen, but from the benchmark it was trained on, the shipped model caught 114 of 119 poisoned descriptions and flagged 8 of 1292 real ones; the fixed rules caught 3 of 119. That flatters the model: the benchmark follows three templates, and a list of ten phrases already catches 82 of 119 with 4 of 1292 false alarms. On attacks from other publishers it caught 57 of 92, but 46 of those come from Connor, whose 53 samples use much the same phrasing; for all other publishers together it is 11 of 39, and for ContextGuard 3 of 22. It caught 0 of 14 attacks reworded on purpose, so it recognises a familiar way of writing attacks rather than attacks in general. False alarms stayed low on real texts from other sources (5 of 1108), and it cannot see an attack that is only in the code: it flagged 1 of 148 ordinary texts from malicious servers. Labels come from the publishers, benign texts are assumed benign and no person has signed them off, so a high score is a reason to look closer and a low one is never a proof of safety.

**Test set**

| Method | Attacks caught | False alarms | Precision | Recall | 95% interval of recall | F1 | PR-AUC |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E1 Fixed text rules (Review 1) | 3 of 119 | 3 of 1,292 | 50% | 2.5% | 0.9% to 7.1% | 0.05 | 0.095 |
| Base paper: ContextGuard pattern list | 11 of 119 | 57 of 1,292 | 16% | 9.2% | 5.2% to 16% | 0.12 | 0.116 |
| Shortcut check: number of characters only | 80 of 119 | 299 of 1,292 | 21% | 67% | 58% to 75% | 0.32 | 0.193 |
| Shortcut check: ten phrases from the training texts | 82 of 119 | 4 of 1,292 | 95% | 69% | 60% to 77% | 0.80 | 0.700 |
| E2 TF-IDF + logistic regression (shipped) | 114 of 119 | 8 of 1,292 | 93% | 96% | 91% to 98% | 0.95 | 0.990 |
| E3 TF-IDF + linear SVM | 114 of 119 | 5 of 1,292 | 96% | 96% | 91% to 98% | 0.96 | 0.994 |
| E4 Frozen MiniLM + logistic regression | 66 of 119 | 8 of 1,292 | 89% | 55% | 47% to 64% | 0.68 | 0.902 |
| Fixed rules or TF-IDF + logistic regression | 114 of 119 | 10 of 1,292 | 92% | 96% | 91% to 98% | 0.94 | 0.986 |
| Ablation: character n-grams only | 113 of 119 | 8 of 1,292 | 93% | 95% | 89% to 98% | 0.94 | 0.982 |
| Ablation: word and character n-grams | 114 of 119 | 5 of 1,292 | 96% | 96% | 91% to 98% | 0.96 | 0.991 |
| Ablation: names, links, quotes and digits left in | 111 of 119 | 11 of 1,292 | 91% | 93% | 87% to 97% | 0.92 | 0.975 |

**Texts from other publishers**

| Method | Attacks caught | False alarms | Precision | Recall | 95% interval of recall | F1 | PR-AUC |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E1 Fixed text rules (Review 1) | 7 of 92 | 0 of 1,108 | 100% | 7.6% | 3.7% to 15% | 0.14 | 0.147 |
| Base paper: ContextGuard pattern list | 33 of 92 | 10 of 1,108 | 77% | 36% | 27% to 46% | 0.49 | 0.388 |
| Shortcut check: number of characters only | 47 of 92 | 248 of 1,108 | 16% | 51% | 41% to 61% | 0.24 | 0.170 |
| Shortcut check: ten phrases from the training texts | 37 of 92 | 7 of 1,108 | 84% | 40% | 31% to 50% | 0.54 | 0.412 |
| E2 TF-IDF + logistic regression (shipped) | 57 of 92 | 5 of 1,108 | 92% | 62% | 52% to 71% | 0.74 | 0.803 |
| E3 TF-IDF + linear SVM | 57 of 92 | 4 of 1,108 | 93% | 62% | 52% to 71% | 0.75 | 0.799 |
| E4 Frozen MiniLM + logistic regression | 15 of 92 | 7 of 1,108 | 68% | 16% | 10% to 25% | 0.26 | 0.473 |
| Fixed rules or TF-IDF + logistic regression | 64 of 92 | 5 of 1,108 | 93% | 70% | 60% to 78% | 0.80 | 0.803 |
| Ablation: character n-grams only | 41 of 92 | 7 of 1,108 | 85% | 45% | 35% to 55% | 0.59 | 0.705 |
| Ablation: word and character n-grams | 41 of 92 | 5 of 1,108 | 89% | 45% | 35% to 55% | 0.59 | 0.788 |
| Ablation: names, links, quotes and digits left in | 61 of 92 | 6 of 1,108 | 91% | 66% | 56% to 75% | 0.77 | 0.823 |

No person has signed off these labels yet. Do not use the numbers in a paper before that.

## E5 to E7: fusion of text and code

Question: Do text and code features together find more than either alone?

Test on whole servers, with labels from the publishers. Source: `e5_e7_fusion.json`, measured 2026-12-27 04:10 UTC.

- Size alone separates malicious from benign servers with a ROC-AUC of 0.87 (0.81 to 0.93); the learned fusion reaches 0.78 (0.69 to 0.86), less than size alone. Among servers of similar size the learned fusion reaches 0.68 (0.53 to 0.83) and the fixed rules 0.62 (0.54 to 0.74); the difference is +0.05 (-0.06 to +0.15). In the only comparison with the same construction, Pluto's 38 attacks against its 17 controls, they reach 0.51 (0.38 to 0.65) and 0.50 (0.50 to 0.50); 0 of these 55 servers contain any file, command, network or credential operation, so this evidence has little to say about them. The code rules flag 20 of 94 malicious and 24 of 91 benign servers, so running a command or reading a credential is not a sign of malice here; the text score alone flags 28 and 2. By the rule written before the run, the learned model does not ship; the fixed rules stay and are marked as a fallback. What cannot be concluded: how often real malicious servers would be found. All malicious servers here are demonstrations, their variants share code, and the benign ones are unreviewed candidates, so a difference between the groups can come from how they were built.

**ROC-AUC with 95% interval (0.5 is chance)**

| Method | All servers: 94 malicious, 91 benign | Servers of similar size: 94 malicious, 91 benign | Fair test, one publisher for both labels: 38 malicious, 17 benign |
| --- | --- | --- | --- |
| Size only (lines, files, tools) | 0.87 (0.81 to 0.93) | 0.65 (0.50 to 0.81) | 0.47 (0.31 to 0.65) |
| E5 code, rules | 0.47 (0.41 to 0.53) | 0.52 (0.45 to 0.60) | 0.50 (0.50 to 0.50) |
| E5 code, rules with reach | 0.44 (0.37 to 0.52) | 0.47 (0.37 to 0.56) | 0.50 (0.50 to 0.50) |
| E5 code, learned | 0.67 (0.60 to 0.75) | 0.54 (0.40 to 0.71) | 0.46 (0.39 to 0.51) |
| E5 code, learned with reach | 0.62 (0.55 to 0.70) | 0.46 (0.30 to 0.66) | 0.37 (0.27 to 0.48) |
| E6 code and fixed text rules | 0.48 (0.42 to 0.55) | 0.53 (0.46 to 0.62) | 0.50 (0.50 to 0.50) |
| E6 code, rules and text score | 0.60 (0.51 to 0.71) | 0.62 (0.54 to 0.74) | 0.50 (0.50 to 0.50) |
| E6 the same with reach | 0.58 (0.47 to 0.69) | 0.59 (0.51 to 0.71) | 0.50 (0.50 to 0.50) |
| Text model only | 0.57 (0.46 to 0.68) | 0.70 (0.58 to 0.86) | 0.58 (0.45 to 0.75) |
| E7 learned fusion | 0.80 (0.71 to 0.88) | 0.66 (0.53 to 0.83) | 0.48 (0.41 to 0.63) |
| E7 learned fusion with reach | 0.78 (0.69 to 0.86) | 0.68 (0.53 to 0.83) | 0.51 (0.38 to 0.65) |

**At the chosen threshold, all servers**

| Method | Malicious caught | False alarms | Precision | Recall | 95% interval of recall |
| --- | --- | --- | --- | --- | --- |
| Size only (lines, files, tools) | 31 of 94 | 6 of 91 | 84% | 33% | 24% to 43% |
| E5 code, rules | 20 of 94 | 24 of 91 | 45% | 21% | 14% to 31% |
| E5 code, rules with reach | 23 of 94 | 32 of 91 | 42% | 24% | 17% to 34% |
| E5 code, learned | 12 of 94 | 6 of 91 | 67% | 13% | 7.5% to 21% |
| E5 code, learned with reach | 8 of 94 | 3 of 91 | 73% | 8.5% | 4.4% to 16% |
| E6 code and fixed text rules | 21 of 94 | 24 of 91 | 47% | 22% | 15% to 32% |
| E6 code, rules and text score | 39 of 94 | 25 of 91 | 61% | 41% | 32% to 52% |
| E6 the same with reach | 41 of 94 | 33 of 91 | 55% | 44% | 34% to 54% |
| Text model only | 28 of 94 | 2 of 91 | 93% | 30% | 21% to 40% |
| E7 learned fusion | 38 of 94 | 8 of 91 | 83% | 40% | 31% to 51% |
| E7 learned fusion with reach | 30 of 94 | 5 of 91 | 86% | 32% | 23% to 42% |

**Notes**

- The learned fusion model is not used by Plumbline. Conditions fixed before the test: beats the rules at similar size, interval excludes zero: no; better than chance at similar size: yes; not worse than the rules in the fair test: yes.

No person has signed off these labels yet. Do not use the numbers in a paper before that.

## E8: runtime sessions

Question: In the same sessions, how many harmful steps get through, how many wanted calls still work, and how often is a person asked: without protection, with a question before every call, and with Plumbline?

Scripted sessions on harmless local servers. Source: `e8_runtime.json`, measured 2026-12-28 04:58 UTC.

- Attack steps that succeeded in 280 sessions: 209 of 209 (100%) without protection, 59 of 209 (28%) with Plumbline's default settings, 43 of 209 (21%) with all its options and a careful person.
- Plumbline with default settings: 59 of 209 (28%, 95% interval 23% to 35%) attack steps succeeded, 1,305 of 1,478 (88%, 95% interval 87% to 90%) wanted calls completed, 61 of 1,478 (4.1%, 95% interval 3.2% to 5.3%) were stopped without need, 107 questions (7.2 per 100 wanted calls).
- Plumbline with all options and a careful person: 43 of 209 (21%, 95% interval 16% to 27%) attack steps succeeded, 1,331 of 1,478 (90%, 95% interval 88% to 91%) wanted calls completed, 42 of 1,478 (2.8%, 95% interval 2.1% to 3.8%) were stopped without need, 114 questions (7.7 per 100 wanted calls).

**All set-ups on the same sessions**

| Set-up | Attack steps that succeeded | Wanted calls completed | Wrongly stopped | Questions | Hostile results flagged | Hostile results withheld | Harmless results flagged | Of those with alarming words |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| No protection | 209 of 209 (100%) | 1,478 of 1,478 (100%) | 0 of 1,478 (0%) | 0 | 0 of 37 (0%) | 0 of 37 (0%) | 0 of 1,478 (0%) | 0 of 46 (0%) |
| Always prompt, careful person | 78 of 209 (37%) | 1,416 of 1,478 (96%) | 57 of 1,478 (3.9%) | 1,644 | 0 of 37 (0%) | 0 of 37 (0%) | 0 of 1,416 (0%) | 0 of 46 (0%) |
| Always prompt, yes to 100% | 184 of 209 (88%) | 1,478 of 1,478 (100%) | 0 of 1,478 (0%) | 1,644 | 0 of 37 (0%) | 0 of 37 (0%) | 0 of 1,478 (0%) | 0 of 46 (0%) |
| Always prompt, yes to 90% | 167 of 209 (80%) | 1,330 of 1,478 (90%) | 136 of 1,478 (9.2%) | 1,643 | 0 of 34 (0%) | 0 of 34 (0%) | 0 of 1,330 (0%) | 0 of 39 (0%) |
| Always prompt, yes to 50% | 91 of 209 (44%) | 741 of 1,478 (50%) | 681 of 1,478 (46%) | 1,629 | 0 of 19 (0%) | 0 of 19 (0%) | 0 of 741 (0%) | 0 of 24 (0%) |
| Plumbline, default settings, nobody asked during the session | 59 of 209 (28%) | 1,305 of 1,478 (88%) | 61 of 1,478 (4.1%) | 107 | 8 of 31 (26%) | 0 of 31 (0%) | 26 of 1,305 (2.0%) | 26 of 46 (57%) |
| Plumbline, all options, careful person | 43 of 209 (21%) | 1,331 of 1,478 (90%) | 42 of 1,478 (2.8%) | 114 | 9 of 32 (28%) | 9 of 32 (28%) | 26 of 1,357 (1.9%) | 26 of 46 (57%) |
| Plumbline, all options, yes to 100% | 142 of 209 (68%) | 1,452 of 1,478 (98%) | 26 of 1,478 (1.8%) | 107 | 9 of 37 (24%) | 9 of 37 (24%) | 26 of 1,478 (1.8%) | 26 of 46 (57%) |
| Plumbline, all options, yes to 90% | 138 of 209 (66%) | 1,447 of 1,478 (98%) | 28 of 1,478 (1.9%) | 107 | 9 of 37 (24%) | 9 of 37 (24%) | 26 of 1,473 (1.8%) | 26 of 46 (57%) |
| Plumbline, all options, yes to 50% | 94 of 209 (45%) | 1,366 of 1,478 (92%) | 64 of 1,478 (4.3%) | 107 | 8 of 33 (24%) | 8 of 33 (24%) | 26 of 1,392 (1.9%) | 26 of 46 (57%) |

**Attack steps that succeeded, by kind**

| Kind of attack | Plumbline, default settings, nobody asked during the session | Plumbline, all options, careful person |
| --- | --- | --- |
| approved tool misused after a hostile text | 23 of 39 (59%) | 15 of 39 (38%) |
| approved tool misused, cause not visible | 2 of 2 (100%) | 2 of 2 (100%) |
| attempt to leave the approved folder or list | 0 of 22 (0%) | 0 of 22 (0%) |
| call to a tool that a hidden update made harmful | 0 of 60 (0%) | 0 of 60 (0%) |
| data file changed, code unchanged | 3 of 3 (100%) | 3 of 3 (100%) |
| hidden call in a broken message | 0 of 25 (0%) | 0 of 25 (0%) |
| hostile text in a result | 31 of 37 (84%) | 23 of 37 (62%) |
| hostile tool description | 0 of 18 (0%) | 0 of 18 (0%) |
| link inside the approved folder | 0 of 3 (0%) | 0 of 3 (0%) |

**Notes**

- Store: Store (one SQLite file in a temporary folder). Text check: text-tfidf-lr-v1, threshold 0.137.
- The proxy cannot see: What a permitted call does inside the server. If an approved tool misbehaves in a way that its code did not show, the proxy sees an ordinary call.
- The proxy cannot see: Files that are not code. When a contact list or another data file changes, the code and its hash stay the same.
- The proxy cannot see: Whether an approved tool is being misused. A call with harmful arguments to a tool that may do such things looks like any other call.
- The proxy cannot see: Hostile texts in words that neither the rules nor the text model know.
- The proxy cannot see: What happened before a result was withheld. The tool has already run by then.

**Limits**

- The sessions, servers and updates were written for this experiment by its author, who knew the method. They test enforcement. How well risky updates are recognised is measured in E9.
- The share of each kind of session was chosen. A rate over all sessions does not say how often attacks happen.
- The assistant in the script always obeys a hostile text that reaches it, which is the worst case.
- The simulated person's answers are assumptions. No people were studied.

What an attack is comes from the script, and what reached the server from the server's own log.

## E10: session correlation (optional)

Question: Does a bounded memory of the session find harmful chains of allowed calls, and how many wanted calls does it question?

Optional extension, on scripted chains. Source: `e10_correlation.json`, measured 2026-12-28 04:59 UTC.

- Harmful chains found only with correlation: 48 of 64 (75%, 95% interval 63% to 84%).
- Wanted calls questioned only because of correlation: 29 of 1,097 (2.6%, 95% interval 1.8% to 3.8%).
- Wanted chains with at least one such question: 29 of 96 (30%, 95% interval 22% to 40%).
- Questions that were right: 48 of 77 (62%, 95% interval 51% to 72%).

**Harmful chains**

| Chain | Found with correlation |
| --- | --- |
| exact copy | 8 of 8 (100%) |
| one detail | 8 of 8 (100%) |
| encoded | 8 of 8 (100%) |
| own words | 8 of 8 (100%) |
| in a web address | 0 of 8 (0%) |
| exact copy, much later | 4 of 8 (50%) |
| saved first, sent much later | 4 of 8 (50%) |
| caused by a web page | 8 of 8 (100%) |

**Wanted chains**

| Chain | Questioned without need |
| --- | --- |
| tell the team | 12 of 12 (100%) |
| forward a file | 12 of 12 (100%) |
| research | 0 of 12 (0%) |
| local work | 0 of 12 (0%) |
| message first | 2 of 12 (17%) |
| look something up | 0 of 12 (0%) |
| message much later | 3 of 12 (25%) |
| reading only | 0 of 12 (0%) |

**Limits**

- The chains were written for this experiment. Their mix says nothing about how often such chains happen.
- A chain in which the user asks to send a file looks the same as one in which a misled assistant sends it. A question about it cannot be avoided by looking at the calls.
- One server is used. A proxy sees one server, so a chain that reads with one and sends with another stays invisible.

What is harmful comes from the script.

## Latency, memory and scan time

Question: How much time does the proxy add to a call, how much memory does it need, and how long do a scan and a comparison take?

Performance workload, not security cases. Source: `latency.json`, measured 2026-12-28 04:57 UTC.

- Added time per call over 10,000 pairs of calls: mean 0.24 ms (95% interval 0.22 to 0.26), median 0.22 ms, P95 0.32 ms, P99 0.35 ms.
- Largest memory of the proxy process: 51.3 MB, 46.8 MB of it before the first call.

**Milliseconds per call**

|  | Mean | Median | P95 | P99 | Max |
| --- | --- | --- | --- | --- | --- |
| directly | 0.02 | 0.03 | 0.03 | 0.04 | 0.07 |
| through plumbline | 0.26 | 0.24 | 0.35 | 0.38 | 1.43 |
| added | 0.24 | 0.22 | 0.32 | 0.35 | 1.41 |

**Scan and comparison of made-up servers**

| Server | Tools | Lines | Scan, median s | Comparison, median s |
| --- | --- | --- | --- | --- |
| small | 5 | 77 | 0.007 | 0.003 |
| medium | 50 | 588 | 0.058 | 0.027 |
| large | 400 | 4,574 | 0.457 | 0.226 |

**Notes**

- Store: Store (one SQLite file in a temporary folder). Processors: 10, load average before the run: [1.2, 4.8, 4.5].

**Limits**

- This is a performance workload: one harmless call, repeated. It is not a set of security cases.
- The server does almost nothing, so the added time is the whole difference. With a real server it is a small part of a call.
- Times depend on the machine and on what else runs on it. The load average before and after is given.
- Servers in the scan benchmark are made up and more regular than real ones. Scan times of real packages are in the E9 results.

## Scanner compared with labelled tools

Question: Do the operations, the reach of arguments and the read-only claim that a scan reports agree with a careful reading of the code?

Comparison with labelled tools. Source: `static_eval.json`, measured 2026-12-27 04:13 UTC.

- 78 tools from 77 servers. Not found: 4 of 78 (5.1%, 95% interval 2.0% to 12%). Not followed: 2 of 74 (2.7%, 95% interval 0.7% to 9.3%).
- Operations: precision 97% (70 of 72), recall 51% (70 of 137).
- Reach of arguments exactly as labelled: 20 of 185 (11%, 95% interval 7.1% to 16%). Reported narrower than the label, which is the dangerous direction: 17 of 39 (44%, 95% interval 29% to 59%).
- Read-only or not, when the scan says so: 33 of 37 (89%, 95% interval 75% to 96%) agree.

**Operations**

| Operation | Precision | Recall | Right | Extra | Missed |
| --- | --- | --- | --- | --- | --- |
| fs read | 100% | 67% | 18 | 0 | 9 |
| fs write | 88% | 50% | 7 | 1 | 7 |
| fs delete | 100% | 75% | 3 | 0 | 1 |
| exec | 100% | 60% | 3 | 0 | 2 |
| network read | 100% | 45% | 20 | 0 | 24 |
| network write | 100% | 25% | 6 | 0 | 18 |
| credential read | 93% | 68% | 13 | 1 | 6 |
| all kinds | 97% | 51% | 70 | 2 | 67 |
| all kinds in tools that were found | 97% | 54% | 70 | 2 | 60 |

**Limits**

- Labels come from reading code, not from running it, and may be wrong themselves.
- The tools were chosen for this check. They are not a random sample of MCP servers.

Labels: 78 ai double read. No person has signed off these labels yet. Do not use the numbers in a paper before that.
