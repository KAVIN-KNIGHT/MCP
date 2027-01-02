# Approved limits and shared causes

Added on 2 January 2027. Both are about what happens after Plumbline has stopped a tool. Scanner and comparison are unchanged, so the
blind test result still describes them. **It says nothing about the two parts below**: they were built and measured on development data.

## Approved limits: `plumbline run --approved-limits`

Without the option, a tool that an update changed waits until a person decides. With it, the tool may run meanwhile, but only as far as
the version a person approved could reach.

1. **Limits.** They come from the record of the approved version, for example "reads files in `notes`".
2. **Lock.** The tool runs in a second copy of the server, one for each tool, under the sandbox of macOS (`sandbox-exec`). Everything is refused
   except the server's own checked files, Python itself, and the approved places. It can neither write, connect, start programs, nor see
   your environment variables.
3. **Question.** A small reporter inside the copy tells Plumbline what was refused. The answer of that call is then held back, the copy is ended,
   and you are asked: "The updated tool tried to read `.../secret.txt`, which the approved version could not."

The reporter can be silenced by hostile code. The lock cannot, because the system applies it. One of the tests does exactly this: its code
first silences the reporter and then tries 18 ways out.

A decision of a person always comes first. A denial ends a copy that is running, and so does a client that cancels the call.

### When a tool qualifies

Everything the update did must be understood, and the lock must make up for it. All of these must hold; otherwise the tool waits, as before.

- The approved version only reads files in places the record names, or reaches nothing at all, and all of its code was followed.
- The one thing that is gone is the check that keeps a path inside its folder, written as
  `if not (FOLDER / name).resolve().is_relative_to(FOLDER)`.
- No other check, setting, call or argument is gone or different. The definition is the same, and nothing changed that affects the whole server.
- The tool has no argument whose part in choosing the file is unknown, such as the name of a user.
- The server is started as a Python script or module from the checked folder.

Tools that write, send, delete or run commands are left out on purpose. They can do harm inside their limits, for example delete the wrong
file in the right folder.

### What it covers today: only our own test servers

Of 651 tools stopped in 54 ordinary development updates, **none** qualifies. Mostly the scan could not follow every call of the approved version,
so nobody can say what its limits are; and most of these tools use the network, which this version opens for no tool. So this shows that
the idea works and can be enforced. **It does not reduce questions in practice.** The next step would be to allow the network addresses the
approved version used, through a filter.

### What an independent review changed

The first version was reviewed before it was committed. The reviewer, an AI agent that had not seen the design discussion, got passwords out of the
environment of other processes, and found lost checks that the first rule let through, for example "only admins may read". Both are fixed, and
all its cases are tests now. The rule was turned around: it no longer lists what disqualifies a tool, but what is understood.

### Limits

- macOS only. Apple marks `sandbox-exec` as deprecated.
- The limit is the folder. If the approved version returned only the first 100 characters of a file, the update may return all of it: the
  record does not hold such details, so this is not noticed.
- Code in the copy can find out whether a file exists, and can leave small memory objects of the system behind. It cannot read through either.
- An attempt that something does after its answer was given is asked about at the next call. Questions about the existence of a file are not reported.
- What a tool keeps in memory is not shared between the copy and the main server.
- A changed answer is not noticed. Texts that read like an instruction are held back, other wrong texts are not.
- Tried with small servers written for the tests, not with the official MCP library.

## Shared causes: `plumbline causes`, and "Decide about all" on the review page

When one helper changes, every tool that uses it waits. Tools are put together only if

- the same functions changed in the same way, and the comparison found the same things (only the line in the file may differ);
- they can do the same kinds of things, so a tool that reads is never put together with one that deletes;
- their definitions did not change, and no question is open that says more, such as an attempt to get out of the limits.

The answer is stored for each tool, and every tool is listed by name, because the same helper can matter more in one than in another.

Measured on the same updates: 651 questions become **506** (22% fewer). One update goes from 62 questions to 9; many have no shared cause.
