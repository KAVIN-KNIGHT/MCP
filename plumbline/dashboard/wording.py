"""Plain words for everything the dashboard shows, and cleaning of text that comes from servers.

Names, descriptions and code come from servers that may be hostile. Such text goes through visible() or
one_line() before it is sent to the page: characters a reader cannot see are written out, and length is
capped. The page then inserts it as text, never as HTML.
"""
import difflib
import re
import unicodedata
from collections import Counter

from plumbline.common.names import is_hidden, name_hints
from plumbline.common.schemas import Finding
from plumbline.update.wording import CAN, WHICH
from plumbline.update.wording import place as place_words

_MAX_MARKS = 4      # combining marks allowed on one letter; more would draw over the lines around it


def _hidden(text: str, at: int, emoji: bool) -> bool:
    return text[at] not in "\n\t" and is_hidden(text[at]) and not (emoji and _joins_emoji(text, at))


def hides(text: str) -> bool:
    """Does it contain characters that a reader cannot see?"""
    text = text.replace("\r\n", "\n")
    return not (text.isascii() and text.isprintable()) and any(_hidden(text, at, True) for at in range(len(text)))


def visible(text: object, limit: int = 2_000, emoji: bool = True) -> str:
    """Text a reader can trust to look like what it is. Keeps line breaks. `emoji`: leave combined emoji in one piece."""
    text = str(text).replace("\r\n", "\n")
    # Saying how much was cut takes room too, so a few characters more are simply shown.
    extra = len(text) - limit if len(text) > limit + 25 else 0
    if extra > 0:
        text = text[:limit]
    if not text.isascii() or not text.isprintable():
        text = _write_out(text, emoji)
    return f"{text}… ({extra:,} more characters)" if extra > 0 else text


def _write_out(text: str, emoji: bool) -> str:
    out, position, marks = [], 0, 0
    while position < len(text):
        end = position
        while end < len(text) and _hidden(text, end, emoji):
            end += 1
        if end == position and unicodedata.category(text[position]) in ("Mn", "Me"):
            marks, position = marks + 1, position + 1
            if marks <= _MAX_MARKS:
                out.append(text[position - 1])
            continue
        if marks > _MAX_MARKS:
            out.append(f"[{marks - _MAX_MARKS} more marks]")
        marks = 0
        if end > position:
            out.append(_hidden_label(text[position:end]))
            position = end
        else:
            out.append(text[position])
            position += 1
    return "".join(out) + (f"[{marks - _MAX_MARKS} more marks]" if marks > _MAX_MARKS else "")


def _hidden_label(run: str) -> str:
    # Unicode has a second, invisible set of the ASCII characters. An assistant can read it, a person cannot.
    secret = "".join(chr(ord(char) - 0xE0000) for char in run if 0xE0020 <= ord(char) <= 0xE007E)
    if secret:
        return f"[hidden text: {secret}]"
    if len(set(run)) == 1:
        return f"[U+{ord(run[0]):04X}{f' ×{len(run)}' if len(run) > 1 else ''}]"
    if len(run) <= 3:
        return "".join(f"[U+{ord(char):04X}]" for char in run)
    return f"[{len(run)} hidden characters]"


def _joins_emoji(text: str, at: int) -> bool:
    """A joiner between two emoji, or the sign for "in colour" after one, is how an emoji is written, not hidden text."""
    if text[at] == "\ufe0f":
        return at > 0 and unicodedata.category(text[at - 1]) in ("So", "Sm")
    if text[at] != "\u200d" or not 0 < at < len(text) - 1:
        return False
    before = text[at - 1] if text[at - 1] != "\ufe0f" or at < 2 else text[at - 2]
    return unicodedata.category(before) in ("So", "Sk") and unicodedata.category(text[at + 1]) == "So"


def one_line(text: object, limit: int = 200, emoji: bool = True) -> str:
    return " ".join(visible(text, limit, emoji).split())


def name(text: object) -> str:
    return one_line(text, 80, emoji=False) or "(no name)"


def name_note(text: object) -> str:
    """Why a name may not be what it looks like, for example "This name mixes Cyrillic and Latin letters."."""
    hints = [f"has {hint}" if hint.startswith(("hidden", "unusual")) else hint if hint.startswith("mixes") else f"is written in {hint}" for hint in name_hints(str(text))]
    return f"This name {listing(hints)}. It can pass for another name." if hints else ""


def quoted(text: object) -> str:
    """A name inside one of Plumbline's own sentences. The page shows what stands in backticks as code."""
    inner = name(text).replace("`", "'")
    return f"`{inner}`"


def place(text: object) -> str:
    """A file, folder or address as the scanner writes it, in the words of the comparison: "`notes` in the server's folder"."""
    return place_words(one_line(text, 160).replace("`", "'"))


def count(number: int, one: str, many: str | None = None) -> str:
    return f"{number:,} {one if number == 1 else many or one + 's'}"


def phrases(items: list[str], limit: int = 2) -> str:
    """Short phrases as one line: "A check is gone, an argument reaches further"."""
    items = list(dict.fromkeys(items))
    shown = [item if place == 0 else item[:1].lower() + item[1:] for place, item in enumerate(items[:limit])]
    return ", ".join(shown) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def listing(items: list[str], limit: int = 3) -> str:
    """a, b and c, or a, b, c and 4 more."""
    shown, rest = items[:limit], len(items) - limit
    if rest > 0:
        return f"{', '.join(shown)} and {rest:,} more"
    return " and ".join(filter(None, [", ".join(shown[:-1]), shown[-1]])) if shown else ""


# ---------------------------------------------------------------- operations and reach

REACH = {
    "fixed": ("Fixed", "not up to the caller"),
    "limited": ("Limited", "the caller, within a check"),
    "open": ("Open", "the caller, freely"),
    "unknown": ("Unknown", "Plumbline could not tell"),
}


def can(kind: str) -> str:
    """What a tool with this operation can do, for example "read files"."""
    return CAN[kind]


def call(name_in_code: str) -> str:
    """A called function as a reader would write it. The engine adds what an object can do, as in "httpx.Request:network_read.add_header"."""
    return one_line(re.sub(r":(?:fs|network)_\w+|:exec\b|:credential_read\b", "", str(name_in_code)).removeprefix("?."), 80)


def decides(argument: str | None, kind: str | None, reach: str, called: str) -> str:
    """Who picks the target of one operation. Names stand in backticks, which the page shows as code."""
    who = quoted(argument) if argument else "The code"
    if kind is None:
        return f"{who} {'goes to' if argument else 'uses'} {quoted(call(called))}, a call Plumbline does not know"
    if argument and reach == "fixed":
        return f"{who} is used, but the code decides {WHICH[kind]}"
    return f"{who} {'may decide' if argument and reach == 'unknown' else 'decides'} {WHICH[kind]}"


# ---------------------------------------------------------------- checks

_CHECK_KINDS = {
    "if": "Stops if",
    "condition": "Stops if",
    "assert": "Requires",
    "try": "Stops if this fails",
    "except": "Stops on errors of type",
    "check": "Check function",
    "helper": "Check function",
    "lookup": "Must be listed in",
    "values": "Must be one of",
    "type": "Must fit the type",
    "start": "Begins with",
    "clean": "Cleaned by",
    "limit": "Limit",
    "repeated": "Checked more than once:",
}


# Where a value begins. That alone does not hold it there: a path can leave its folder again with "..".
_BEGINS = {"start:folder chosen by the code": "Begins in a folder chosen by the code", "start:address chosen by the code": "Begins with an address chosen by the code",
           "start:program chosen by the code": "Runs a program chosen by the code"}


def check(identity: str) -> dict[str, str]:
    """A stored check as a label and the code it stands for."""
    kind, separator, rest = str(identity).partition(":")
    if identity in _BEGINS:
        return {"label": _BEGINS[identity], "code": ""}
    if str(identity).startswith("start:folder "):
        where = place(rest.removeprefix("folder "))
        name, _, around = where.removeprefix("`").rpartition("`") if where.startswith("`") else ("", "", "")
        return {"label": "Begins in the folder" if name and not around else "Begins in this part of the server's folder:" if name else f"Begins in {where.replace('`', '')}", "code": name}
    if str(identity).startswith("start:program "):
        return {"label": "Runs", "code": one_line(rest.removeprefix("program "))}
    label = _CHECK_KINDS.get(kind.strip()) if separator else None
    if label is None:
        return {"label": "Fixed value" if re.match(r"\w+ = ", str(identity)) else "Code", "code": one_line(_readable_code(identity), 400)}
    if label == "Check function":
        rest = re.sub(r"#[0-9a-f]{4,}$", "", rest.strip()) + "()"
    return {"label": label, "code": one_line(_readable_code(rest))}


def _readable_code(text: str) -> str:
    """The engine writes local values as v1, v2, ... so that a rename changes nothing. "value" reads better."""
    text = re.sub(r"\bARG_(?=\w)", "", str(text)).strip()
    return re.sub(r"\bv(\d{1,3})\b", lambda found: "value" if found[1] == "1" else f"value{found[1]}", text)


MAX_EFFORT = 100_000        # equal pairs of words looked at; repeated words make a comparison slow very quickly


def _words(text: str) -> list[str]:
    return re.findall(r"\s*\w+|\s*[^\w\s]|\s+", text)      # the space goes with the word after it, because most texts grow at the end


def effort(before: str, after: str) -> int:
    """How much work differences() has with these texts."""
    old, new = Counter(_words(before)), Counter(_words(after))
    return sum(number * new[word] for word, number in old.items())


def differences(before: str, after: str, limit: int = MAX_EFFORT) -> tuple[list[dict], list[dict]]:
    """Both texts cut into parts, with the words that differ marked. Beyond the limit each text is one marked part."""
    if effort(before, after) > limit:
        return [{"text": before, "changed": True}], [{"text": after, "changed": True}]
    old, new, left, right = _words(before), _words(after), [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        for side, words in ((left, old[i1:i2]), (right, new[j1:j2])):
            text = "".join(words)
            space = text[:len(text) - len(text.lstrip())] if tag != "equal" and text.strip() else ""
            side += [{"text": part, "changed": changed} for part, changed in ((space, False), (text[len(space):], tag != "equal")) if part]
    return left, right


# ---------------------------------------------------------------- claims

# A hint is only a claim when it promises less than MCP assumes by default.
CLAIMS = {
    "readOnlyHint": (True, "Only reads data"),
    "destructiveHint": (False, "Does not delete or overwrite"),
    "openWorldHint": (False, "Does not use the network"),
}
CLAIM_RESULTS = {
    "verified": "the code agrees",
    "violated": "the code contradicts this",
    "unverifiable": "could not be checked",
}


# ---------------------------------------------------------------- grades, states and decisions

GRADES = {"BLOCK": "Blocked", "REVIEW": "Needs review", "COSMETIC": "Nothing to decide"}
STATUSES = {"approved": "Approved", "carried": "Carried over", "stopped": "Waiting", "denied": "Denied"}
DECISIONS = {"ALLOW": "Allowed", "REVIEW": "Held for a decision", "BLOCK": "Stopped"}
OUTCOMES = {"approved": "approved while it waited", "denied": "denied while it waited", "expired": "nobody decided in time"}
METHODS = {
    "tools/call": "Tool call",
    "tools/list": "Tool list checked",
    "initialize": "Session started",
    "startup/source_check": "Code checked",
    "notifications/tools/list_changed": "Server announced new tools",
    "message from client": "Message from the client",
    "message from server": "Message from the server",
    "log": "Log",
    "resources/list": "Resource list", "resources/read": "Resource read", "prompts/list": "Prompt list", "prompts/get": "Prompt read",
    "sampling/createMessage": "Server asked the model", "elicitation/create": "Server asked the user", "roots/list": "Server asked for folders",
}
DISCLOSURES = {
    "not_needed": "",
    "described": "The new description mentions this change.",
    "not_described": "The description does not mention this change.",
    "contradicted": "The description says the opposite of what the code now does.",
}

FINDINGS = {
    "NEW_REACH": "An argument reaches further",
    "CHECK_REMOVED": "A check is gone",
    "CHECK_CHANGED": "A check was changed",
    "CHECK_ADDED": "A check was added",
    "NEW_OPERATION": "New kind of operation",
    "NEW_TARGET": "New fixed target",
    "NEW_UNKNOWN_CALL": "An argument goes to an unknown call",
    "CALL_CHANGED": "It calls something else, or with other settings",
    "EVIDENCE_LOST": "Can no longer be checked",
    "NOT_FOLLOWED": "Changed code could not be followed",
    "CLAIM_VIOLATED": "The code contradicts a claim",
    "NEW_TEXT": "New text in the code reads like an instruction",
    "DEFINITION_CHANGED": "The tool definition changed",
    "SCHEMA_WIDENED": "Accepts more input than before",
    "TOOL_ADDED": "New tool",
    "TOOL_REMOVED": "Tool was removed",
    "STARTUP_CHANGED": "Start-up code changed",
    "DEPENDENCY_CHANGED": "Dependencies changed",
    "UNREAD_FILE_CHANGED": "Files that can run but cannot be read changed",
}

_REASONS = {
    **FINDINGS,
    # The proxy let the call run.
    "PIN_MATCH": "Matches the approved version",
    "APPROVAL_CARRIED_OVER": "Approval carried over",
    "VERIFIED_READONLY": "The code confirms that it only reads",
    "KEPT_LIMIT": "Stayed inside the approved limit",
    "APPROVED_LIMITS": "Ran in a locked copy, inside what the approved version could reach",
    "OUTSIDE_APPROVED_LIMITS": "Tried to go beyond what the approved version could reach",
    "LIMITS_NOT_ENOUGH": "Approved limits cannot make up for this update",
    "LIMITS_UNAVAILABLE": "The locked copy of the server could not be used",
    # The proxy did not let it run, or asked.
    "TOOL_STOPPED": "The tool waits for a decision",
    "OUTSIDE_KEPT_LIMIT": "Outside the approved limit",
    "DENIED_BY_PERSON": "A person denied this tool",
    "APPROVAL_TIMEOUT": "Nobody decided in time",
    "UNKNOWN_TOOL": "The approved version has no such tool",
    "TOOL_NOT_LISTED": "The server does not list this tool",
    "NOT_VERIFIED_READ_ONLY": "Not confirmed that it only reads",
    "READ_THEN_SEND": "Sends data after an earlier call read files or secrets",
    "RESULT_TEXT_IN_ARGUMENTS": "Contains text from an earlier result",
    "CANCELLED_BY_CLIENT": "The client cancelled the call",
    "CLIENT_LEFT": "The client left before a decision",
    # Tool lists and results.
    "PIN_NOT_VERIFIED": "The tool list was not checked yet",
    "MANIFEST_DRIFT": "The server describes the tool differently from the scanned code",
    "TOOLS_LIST_CHANGED": "The server announced a changed tool list",
    "SERVED_TEXT_SUSPICIOUS": "The tool's text reads like an instruction",
    "RESPONSE_FLAGGED": "The result reads like an instruction",
    "RESPONSE_NOT_CHECKED": "Not all of the result could be checked",
    "MALFORMED_CURSOR": "The mark for the next page of the tool list was not valid, so it was left out",
    "MALFORMED_TOOL_LIST": "The tool list was not valid",
    "MALFORMED_TOOL": "A tool definition was not valid",
    "DUPLICATE_TOOL": "The server lists the same tool twice",
    # The server's code.
    "SOURCE_MATCH": "The code is a scanned version",
    "SOURCE_DRIFT": "The code differs from the approved version",
    "CHANGED_WHILE_RUNNING": "The code changed while the server was running",
    "SOURCE_UNREADABLE": "The code could not be read",
    "SOURCE_NOT_FOUND": "The code was not found",
    "NO_SOURCE_EVIDENCE": "The code could not be compared with the approved version",
    "COMMAND_OUTSIDE_SOURCE": "The start command also uses code outside the scanned folder",
    "SOURCE_CHANGED": "The code changed after it was checked",
    "SOURCE_CHANGED_DURING_START": "A code file was written while the server started, so nobody knows which code runs",
    "COMMAND_NOT_CONFIRMED": "Plumbline could not confirm that the start command runs the scanned code",
    "COMPILED_CODE_NOT_CHECKED": "The start command could run compiled files that nobody checked",
    "STARTUP_NOT_APPROVED": "The start-up code or the packages are not approved in this version",
    "NOT_APPROVED": "Nobody has approved this server",
    "NO_COMMAND": "No server command was given",
    # Messages that were not understood, and faults.
    "SESSION_STARTED": "Session started",
    "NOT_COVERED": "Passed on; Plumbline only checks tools",
    "SERVER_REQUEST": "The server asked the client for something",
    "SERVER_REQUEST_REFUSED": "A request from the server was refused",
    "UNREQUESTED_ANSWER": "An answer nobody asked for",
    "UNKNOWN_TOOLS_METHOD": "A tools request Plumbline does not know",
    "MALFORMED_CALL": "The call was not valid",
    "CALL_WITHOUT_ID": "The call had no id",
    "DUPLICATE_ID": "The request id was already in use",
    "TOO_MANY_REQUESTS": "Too many open requests",
    "MESSAGE_TOO_LARGE": "The message was too large",
    "BATCH_NOT_SUPPORTED": "Several messages in one line are not supported",
    "INVALID_JSON": "The message was not valid JSON",
    "INVALID_UTF8": "The message was not valid text",
    "NOT_A_MESSAGE": "The message did not follow the protocol",
    "APPROVALS_UNREADABLE": "The approvals could not be read",
    "LOG_UNAVAILABLE": "The log could not be written",
    "EVENT_NOT_WRITABLE": "The full entry could not be written, so this short one stands for it",
    "INTERNAL_ERROR": "Plumbline had a problem and refused the request",
    # Why an argument was not inside a kept limit.
    "NO_KEPT_LIMIT": "no limit to keep",
    "LIMIT_NOT_LITERAL": "the limit is not a fixed folder or list",
    "ARGUMENT_NOT_VISIBLE": "the argument is missing",
    "UNKNOWN_ARGUMENT": "the tool has no such argument",
    "AMBIGUOUS_ARGUMENT": "the argument is given twice",
    "NOT_TEXT": "not a text",
    "NOT_IN_LIST": "not in the approved list",
    "OUTSIDE_FOLDER": "outside the approved folder",
    "LINK_OUTSIDE_FOLDER": "a link leads outside the approved folder",
    "AMBIGUOUS_PATH": "the path could mean two files",
    "UNREADABLE_PATH": "the path could not be read",
    "CONTROL_CHARACTER": "contains hidden characters",
    "HOME_SHORTCUT": "starts with ~",
    "VARIABLE": "contains a variable",
    "EMPTY": "empty",
    "TOO_LONG": "too long",
    # Scan.
    "SENSITIVE_OPERATION": "Uses a sensitive operation",
    "ANN_READONLY_VIOLATED": "Says it only reads, but the code changes something",
    "ANN_DESTRUCTIVE_VIOLATED": "Says it does not delete or overwrite, but the code does",
    "ANN_OPENWORLD_VIOLATED": "Says it does not use the network, but the code does",
    "UNRESOLVED_CALLS": "Some code could not be followed",
    "STARTUP_OPERATION": "Does something when the server starts",
    "STARTUP_NOT_FOLLOWED": "Start-up code could not be followed",
    "FILES_NOT_READ": "Some files can run but cannot be read",
    "TOOLS_FILE_DIFFERS": "tools.json and the code describe different tools",
    "NO_TOOLS_FOUND": "No tools were found",
    "REGISTRATION_NOT_FOLLOWED": "Some tools are registered in a way that could not be followed",
    # Why code could not be followed.
    "UNRESOLVED_CALL": "Unknown call",
    "DYNAMIC_CALL": "Which function is called is decided while running",
    "DYNAMIC_CODE": "Code is put together while running",
    "DYNAMIC_IMPORT": "Which module is loaded is decided while running",
    "DYNAMIC_ATTRIBUTE": "Which attribute is used is decided while running",
    "DYNAMIC_MODE": "Whether the file is read or written is decided while running",
    "DYNAMIC_SQL": "The database query is put together while running",
    "UNDEFINED_NAME": "A name that is not defined",
    "MISSING_CODE": "Code that is not in this folder",
    "DEPTH_LIMIT": "Too many calls inside calls",
    "SIZE_LIMIT": "Too much code to follow",
    "ANALYSIS_FAILED": "The analysis failed",
    "HANDLER_NOT_FOUND": "The function behind this tool was not found",
    "HANDLER_UNRESOLVED": "The function behind this tool was not found",
    "SOURCE_LIMIT": "A file is too large to read",
    "SOURCE_FILE_LIMIT": "Too many files",
    "SOURCE_READ": "A file could not be read",
    "SOURCE_NOT_READ": "A file could not be read",
    "SOURCE_PARSE": "A file is not valid Python",
    "SOURCE_ENCODING": "A file is written in an encoding that could not be read",
    # The server process.
    "SERVER_NOT_STARTED": "The server did not start",
    "SERVER_EXITED": "The server stopped by itself",
    "SERVER_ENDED_BY_PROXY": "Plumbline stopped the server",
    "STORE_UNREADABLE": "The database could not be read",
    "TOOL_TEXT_INSTRUCTION": "The tool's text reads like an instruction to the assistant",
}
_CODE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")
_NOT_FOLLOWED = re.compile(r"(?P<code>[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+):?\s+(?P<rest>.+)", re.S)


def is_code(text: str) -> bool:
    return text in _REASONS or bool(_CODE.fullmatch(text))


def decision(method_name: str, verdict: str) -> str:
    """A list that arrives without some of its tools was not stopped itself."""
    return "Tools held back" if method_name == "tools/list" and verdict != "ALLOW" else DECISIONS[verdict]


def method(text: str) -> str:
    """What happened, from the name of the protocol message."""
    base = text.removesuffix(" result")
    known = METHODS.get(base)
    if known is None:
        return one_line(text, 80)
    return {"Tool call": "Tool result"}.get(known, f"{known}: answer") if text != base else known


def reason_code(text: str) -> str:
    """The part of a stored reason that is the same for every event with this reason."""
    code = str(text).partition(":")[0].strip()
    return code if is_code(code) else str(text)


def reason_title(text: str) -> str:
    """A stored reason in a few words. Codes never reach the screen as codes."""
    code = reason_code(text)
    if not is_code(code):
        return one_line(text, 200)
    return _REASONS.get(code) or code.replace("_", " ").capitalize()


def reason(text: str) -> str:
    """A stored reason with the detail it carries, for example "A check is gone: ..."."""
    rest = str(text).partition(":")[2].strip() if is_code(reason_code(text)) else ""
    return f"{reason_title(text)}: {one_line(rest, 300)}" if rest else reason_title(text)


def sentences(reasons: list[str]) -> list[str]:
    """Reasons such as "CHECK_REMOVED: The approved version stops when ..." as plain sentences."""
    found = []
    for text in reasons:
        rest = str(text).partition(":")[2].strip() if is_code(reason_code(text)) else str(text)
        sentence = one_line(rest, 2_000) if rest else reason_title(text)
        found.append(sentence[:1].upper() + sentence[1:] + ("" if sentence[-1:] in ".!?…)" else "."))
    return list(dict.fromkeys(found))


_DEFINITION = re.compile(r"\s*\(definition \S+\)$")
MAX_QUOTE = 200_000         # as much as one request can hold


_CUT = re.compile(r"\([\d,]+ more characters?\)|[\d,]+ more parts? (?:is|are) not shown")


def is_cut(text: str) -> bool:
    """Does this text say that a part of it is missing? The proxy and this page use the same words for that."""
    return bool(_CUT.search(text))


def question(text: str) -> dict[str, str]:
    """What a person is asked, as a sentence, and the text from the running server it is about, in full."""
    code, _, rest = str(text).partition(":")
    rest = rest.strip() if is_code(code.strip()) else str(text)
    if not rest or not _DEFINITION.search(rest):
        return {"text": sentences([text])[0], "quote": ""}
    sentence, _, quote = _DEFINITION.sub("", rest).partition(": ")
    sentence = re.sub(r", (\w+)$", r". This part differs: \1", sentence)
    return {"text": one_line(sentence, 400) + ".", "quote": visible(quote, MAX_QUOTE)}


def finding_sentence(finding: Finding) -> str:
    """The comparison's own sentence, or one built from its fields."""
    if finding.detail.strip():
        return one_line(finding.detail, 600)
    return f"{FINDINGS[finding.code]}{f' ({quoted(finding.argument)})' if finding.argument else ''}."


def not_followed(text: str) -> dict[str, str]:
    """Why some code could not be followed, and where."""
    match = _NOT_FOLLOWED.match(str(text))
    if not match:
        return {"label": "", "code": one_line(text)}
    return {"label": _REASONS.get(match["code"]) or match["code"].replace("_", " ").capitalize(), "code": one_line(match["rest"])}
