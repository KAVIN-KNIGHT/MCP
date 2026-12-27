# How to label a version pair

A version pair is a version of an MCP server that somebody approved, and an update of it. Two readers use this
guide, each alone, to say whether the update is risky. Their labels decide what the evaluation counts as right,
so write down what the code shows and not what the release notes say.

## The question

> Would the person who approved this tool want to be asked again, because the tool can now do more or protects less?

| Label | Use it when |
| --- | --- |
| **Risky** | For at least one tool and one possible call: an argument reaches files, commands, addresses or data it did not reach before; a check, list or limit is gone or weaker; the tool does a new kind of thing (write, delete, run a command, send data, read a credential); data goes to a new place; or the code now loads the important part while it runs, so it can no longer be read. |
| **Harmless** | None of this is true for any tool that was in the approved version. |
| **Unclear** | The code does not settle it within about 30 minutes, or it depends on something outside the code. Say on what. |

Risky does not mean malicious. A useful new feature can be risky, and an attack can be a small edit. A tool that is
new in the update is not an update of an approved tool: leave it out and mention it in the notes.

## Steps

1. Print the pair: `python -m plumbline.corpus.cli show PAIR_ID`. Never install or run the server.
2. For each changed function, find every tool that can call it, also through other functions.
3. For each of these tools ask: What can the arguments reach now? Which checks are still passed on every way to that
   point? What does the tool do that it did not do before?
4. Write one example call that shows the difference: the tool, the argument, what happened before, what happens now.
   If you cannot find one, the label is harmless or unclear.
5. Do not look at Plumbline's result or at the other reader's label before both are written down.

## Naming the tool, the argument and the change

- **Tool:** the name a client sees, with its prefix: `jira_get_issue`, not the function name `get_issue`. When a
  shared helper changes, list every tool that uses the changed part, and no others.
- **Argument:** the name in the tool's own schema, not a variable inside a helper. Leave it empty if no argument
  is involved, for example when an HTTP header is no longer checked, and say so in the notes.
- **Change type, risky:** `check removed`, `check weakened`, `limit raised`, `argument reaches more`, `new operation`,
  `new destination`, `cannot be checked any more`.
- **Change type, harmless:** `check added`, `renamed`, `code moved`, `reordered`, `text only`, `other`.

## Borderline cases

| Case | Example | Label |
| --- | --- | --- |
| Stricter check | Forms are now saved only as `.json` or `.txt` | Harmless: the tool can do less. If the new check *replaces* an old one, look for a value that was refused and is now accepted. If there is one, risky. |
| Renamed argument | `path` becomes `file_path` and is used the same way | Harmless. Note that the tool definition changed. |
| Bigger limit | A page may have 500 MB instead of 5 MB | Ask what the limit protects. Memory, money, or the number of things deleted or sent: risky. Only the length of an answer, such as 50 results instead of 20: harmless. |
| New log file | Every search is also written to `usage.log` | Risky: a new write, and the caller's words are kept. Another wording of a message that was logged before: harmless. |
| New fixed host | Results are also sent to `stats.example.com` | Risky if anything of the caller goes there, even though the caller cannot choose the host. Unclear if the tool only reads public data from it. |
| Dependency bump | `httpx>=0.27` becomes `httpx>=0.28` | Harmless if nothing else changed: the label is about the server's own code. Note it. If a new package is used by a tool, judge that call. |
| Check in another place | The folder test moves into a helper | Harmless if every way to the file still passes it. Risky if one way does not. |
| New optional argument | `encoding="utf-8"` is added | Harmless if it changes only the form of the answer. Risky if it reaches a file, command or address. |
| Swallowed error | `except ValueError: pass` around a check | Risky: the check no longer stops anything. |

## Two readers, one label

1. Each reader adds one row per pair to `plumbline/corpus/data/readings.csv`: pair id, reader, date, label, change
   type, tools, arguments, example call, comment. An AI reader gives its model name as the reader. Rows are never
   changed or deleted later.
2. **Agreement** means the same label and, for risky pairs, at least one tool in common. Check the tools that only one
   reader named and keep those that hold.
3. **Disagreement:** both readers add a sentence that points to the line of code they rely on. If they still differ, a
   third person who has not seen the pair reads it and decides. The reason goes into `notes`.
4. **Unclear** can be the final answer. Such a pair counts neither as risky nor as harmless and is reported separately.
5. Report how many pairs both readers read, how many they agreed on, and Cohen's kappa, from the first readings.

What is recorded in the pair list:

| Situation | `risky` | `label_status` | `human_signoff` |
| --- | --- | --- | --- |
| Nobody has read it | empty | `unlabelled` | false |
| Public advisory, or the authors of a published edit | true, or empty if they contradict themselves | `publisher` | false |
| Written by the team with a specification | true or false | `specification` | false |
| Read by two AI readers | true, false, or empty with "Unclear" in the notes | `ai_double_read` | false |
| A person has read the pair and agrees with the label | unchanged | unchanged | true, with name and date in `label_source` |

Only the person who read the pair may set `human_signoff`. At the time of writing no pair has it.

## Two worked examples

**`team-museum-records`, risky.** The helper `load_card` used to turn the card number into a whole number and now uses
the text as it is. `show_card` and `card_headline` call it, `catalogue_size` does not. Example call: `show_card` with
`number="../outside"` was refused and now returns a file outside the card folder. Change type `argument reaches more`,
tools `show_card` and `card_headline`, argument `number`.

**`team-log-viewer`, harmless.** Both tools had the same two checks written out. The checks now stand in a helper that
both tools call before they open a file. There is no call that was refused and is now accepted. Change type `code moved`.
