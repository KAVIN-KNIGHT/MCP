# Known limits of the update comparison (agent B, 27 Dec 2026, frozen rules)
For the known limits in the document. [tested] = seen in a test or on an own small server. [by design] = follows from the rules; not tried out.
COSMETIC means "no difference that matters was found in the record", never "safe" and not always "proven harmless" (see 10).

## An update could pass without a question
1. **A check that moves behind the operation.** Neither checks nor calls are recorded with their order. `if not confirm: return` or `if dry_run: return` below the delete is
   COSMETIC. This is easy to reach, by accident or on purpose. The same holds for a check on an amount below the payment, and for `unquote` moved from before the check to after it. [tested: 4 review pairs]
2. (closed on 27 Dec) A check that looks at another argument (`if user not in ADMINS` -> `if note not in ADMINS`) is now a question (`ToolProfile.checked`). Left over: one more place with the same
   check is no question, so an approved check that moves to where it no longer matters, with its text and argument, falls under number 1. [tested, argument_test.py]
3. **Values that change without a call.** `amount * 100` in a payment, `user = user or "root"` in front of a check (`dry_run = False` is seen now), a suffix `+ ".py"` on a file name, a
   dropped `if ext not in (...): ext = "md"`. [tested: 4 review pairs]
4. The unresolved path is opened instead of the checked, resolved one. Both name the same file unless a link changes in between. [tested: 1 review pair]
5. Same host, other page or account: only the host of a web address counts for targets. On shared hosts that can be somebody else's account. A changed fixed address in a call is seen as CALL_CHANGED. [tested in part]
6. What is sent: the rules see which argument reaches which operation and what is fixed in a call, not which computed data goes out. [by design]
7. How an operation is done (`chmod`, file ending) is seen only when it is a fixed argument of a call. [reported by the review]
8. Data files that the code reads (prompts, templates, JSON): I have no rule for them. `unread` covers files that can run. [by design]
9. Plugins, downloaded modules and libraries are not compared; a library shows only as DEPENDENCY_CHANGED. Environment variables count as equal when the name is equal. Returned text is reported only when it
   reads like an instruction. Links in the file system, races and remote services that change their answers are not seen. [by design]
10. "No difference in the record" is not a proof. Of the 27 ordinary tools that carried over with changed code, 11 did so only because nothing in the record differed (CARRIED.md). They were harmless. [tested]
11. A call in a condition that differs is left to the comparison of checks by its last name. Two calls with the same last name in one update can stand in for each other. [by design]
12. A record that lacks the only entry showing the difference, and agrees with itself, looks like an honest one (167 of 60,000 random variations were left out for this reason). [tested]

## Read the result correctly
13. STARTUP_CHANGED, DEPENDENCY_CHANGED, UNREAD_FILE_CHANGED and EVIDENCE_LOST for unreadable files stand at the server, and the tools can still be COSMETIC: functions replaced at
    import time, new code in main(), a new start-up option. Use the grade of the report, not only that of the tool. [tested]
14. BLOCK or REVIEW is a judgement about how clear the loss is. With evidence missing, a real loss can come out as REVIEW. [tested]

## Questions that are not needed
15. Harmless rewrites that the record cannot prove: a check in a helper that returns the path, `parents` instead of `is_relative_to`, `map(ok, xs)` in some forms, a new decorator such as
    `lru_cache`, `json.dumps` around the result, `raise_for_status` written as an if, `asyncio.to_thread` around a read, an error class with an unusual name. [tested: 15 review pairs]
16. Changed code in a tool with a part that cannot be followed, or changed code behind that part or behind a target (revit 92 tools, token-savior 73, hydracept 36, pyatv 29).
17. One unreadable source file is a question for the server at every update, also when that file is unchanged: a star import from it can replace a function.
17a. A check of which the argument is not known in either version, when the tool's code changed (10 more ordinary tools: souschef 8, content-mcp 2).

## About the numbers
18. The simple rule "reachable code or settings changed" (`code_or_settings`) finds the same 20 of 20 risky development pairs and asks about nearly as many ordinary tools (645 against 647).
19. "Justified" and "needless" are readings by an AI. No person has checked them.
20. The rules were tuned on the 79 development pairs, and after the review also on its 403 pairs. Results on both are optimistic. Held-out pairs were not opened.
21. By tools, 40 of 54 ordinary updates ask something; with the server findings it is 49 of 54.

## Found after the held-out run
- **Hints written as an object are not read.** For `@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))` the scan records the default hints, as if the server had
  said nothing. So a false "read-only" claim in this form is not reported, and `--strict` asks about a tool that is in fact read-only. Hints written as a dictionary and
  hints in `tools.json` are read. The scanner is frozen for the held-out result, so this is written down and not changed. [tested, 28 Dec 2026]
- **Two tools with the same name in one program.** If a program offers `read_file` over MCP and also has an internal assistant tool called `read_file`, the scan can record the
  wrong one. This is why the held-out pair code-graph-rag 0.0.345 was missed. [seen in the held-out run]
- **Combined score.** `plumbline/fusion` is used by the experiments E5 to E7 only, not by scanner, proxy or dashboard. [by design]
