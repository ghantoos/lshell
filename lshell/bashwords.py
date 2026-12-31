"""The words that bash makes of a command line.

lshell hands the text of a command to bash, which expands it once more. The path
policy has to be applied to the words that the command receives in the end, so this
module expands the text in the same way: quotes, {a,b} lists, "~" and wildcards.
What cannot be predicted is refused.
"""

import fnmatch
import glob
import os
import re
import shlex
import subprocess

MAX_WORDS = 4096

# How a character can still be used by the expansions that follow.
LITERAL = 0
ACTIVE = 1

_SEPARATORS = " \t\n;&|()<>"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=")
_PLAIN = re.compile(r"[\w./-]+")
_CONTROL = re.compile(r"[\x00-\x1F\x7F]")
# What ${...} may contain. The other forms evaluate the value of a variable.
_PARAMETER = re.compile(
    r"#?(?:[A-Za-z_]\w*|\d+|[@*#?$!-])"
    r"|(?:[A-Za-z_]\w*|\d+|[@*])"
    r"(?::?[-+=?]|%%?|##?|//?|\^\^?|,,?)[^'\"`$\\(){}<>]*"
    r"|[A-Za-z_]\w*:\d+(?::\d+)?",
    re.ASCII,
)
_SEQUENCE = re.compile(
    r"(?:([+-]?\d+)\.\.([+-]?\d+)|([A-Za-z])\.\.([A-Za-z]))(?:\.\.([+-]?\d+))?"
)


class UnpredictableWord(ValueError):
    """The word depends on something that lshell does not know."""


class UnexpectedSyntax(UnpredictableWord):
    """The text is more than the name of a command and its arguments."""


class Word:
    """A word before {a,b}, "~" and wildcards are expanded."""

    def __init__(self):
        self.chars = []
        self.quoted = False
        self.redirection = False
        # Set for the word of >&word and <&word.
        self.copy = False
        # Set when the word contains a command substitution or ${...}.
        self.opaque = False
        # Set when the word contains "$$", which is not known here.
        self.process_number = False
        # The command lines of $(...), `...`, <(...) and >(...).
        self.substitutions = []

    def text(self):
        """Return the characters of the word."""
        return "".join(char for char, _ in self.chars)

    def assigned_name(self):
        """Return NAME when bash reads NAME=value, or None. Quotes make it plain text."""
        match = _ASSIGNMENT.match(self.text())
        if match and all(state == ACTIVE for _, state in self.chars[: match.end()]):
            return match.group(1)
        return None


def _skip_substitution(text, start):
    """Return the index after $(...), ${...} or `...`."""
    if text[start] == "`":
        end = start + 1
        while end < len(text) and text[end] != "`":
            end += 2 if text[end] == "\\" else 1
        if end >= len(text):
            raise UnexpectedSyntax(text[start:])
        return end + 1
    opening = text[start + 1]
    closing = ")" if opening == "(" else "}"
    depth = 0
    quote = ""
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == "\\" and quote != "'":
            index += 1
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise UnexpectedSyntax(text[start:])


def _substituted_line(text, start, end, in_double):
    """Return the command line of the substitution between start and end."""
    if text[start] != "`":
        return text[start + 2 : end - 1]
    line = text[start + 1 : end - 1]
    if in_double and "\\" in line:
        # Versions of bash do not agree on what it means.
        raise UnexpectedSyntax(text[start:end])
    return re.sub(r"\\([$`\\])", r"\1", line)


def substitutions(text):
    """Return the command lines of $(...), `...`, <(...) and >(...) in a command line."""
    found = []
    in_double = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "'" and not in_double:
            index = text.find("'", index + 1)
            if index < 0:
                raise UnexpectedSyntax(text)
        elif char == '"':
            in_double = not in_double
        elif char == "`" or (
            text[index + 1 : index + 2] == "("
            and (char == "$" or char in "<>" and not in_double)
        ):
            end = _skip_substitution(text, index)
            found.append(_substituted_line(text, index, end, in_double))
            index = end
            continue
        index += 1
    return found


def has_unquoted_control(text):
    """Return True for a control character that is not a tab or a line break in quotes.

    Bash reads other line breaks as the end of a command, or of a comment. They are also
    refused in $(...), `...` and ${...}, and next to a here-document.
    """
    if not _CONTROL.search(text):
        return False
    if _CONTROL.search(text.replace("\n", "").replace("\t", "")):
        return True
    in_double = False
    previous = " "
    index = 0
    while index < len(text):
        char = text[index]
        end = index + 1
        if char == "\\":
            end = index + 2
        elif char == "'" and not in_double:
            index = text.find("'", end)
            if index < 0:
                return True
            end = index + 1
            previous = char
            index = end
            continue
        elif char == '"':
            in_double = not in_double
        elif char == "`" or (
            text[end : end + 1] in ("(", "{")
            and (char == "$" or char in "<>" and not in_double)
        ):
            try:
                end = _skip_substitution(text, index)
            except UnexpectedSyntax:
                return True
        elif not in_double:
            if text.startswith("<<", index):
                return True
            if char == "#" and previous in _SEPARATORS:
                end = len(text)
        elif char in "\t\n":
            index = end
            continue
        if _CONTROL.search(text, index, end):
            return True
        previous = char
        index = end
    return in_double


def _read_dollar(text, index, word, in_double):
    """Add what "$" stands for to the word, and return the index after it."""
    following = text[index + 1 : index + 2]
    if following and following in "({":
        word.opaque = True
        end = _skip_substitution(text, index)
        if following == "(":
            word.substitutions.append(_substituted_line(text, index, end, in_double))
        elif not _PARAMETER.fullmatch(text[index + 2 : end - 1]):
            raise UnexpectedSyntax(text[index:end])
        return end
    if (following and following in "[-") or (following and following in "'\"" and not in_double):
        raise UnpredictableWord(text[index:])
    if _NAME.match(following):
        # lshell replaces variables before it calls bash.
        raise UnpredictableWord(text[index:])
    if following and following in "123456789@*!":
        # Empty, but what follows is no longer at the start of the word.
        word.chars.append(("", LITERAL))
        return index + 2
    if following and following in "0#?":
        value = "bash" if following == "0" else "0"
        word.chars.extend((char, LITERAL) for char in value)
        return index + 2
    if following == "$":
        word.process_number = True
        word.chars.append(("0", LITERAL))
        return index + 2
    word.chars.append(("$", LITERAL))
    return index + 1


def _is_kept_before_redirection(word):
    """Return False for the number in 2>file, which is not an argument."""
    if word.chars[:1] == [("{", ACTIVE)]:  # {NAME}>file sets a variable
        raise UnexpectedSyntax(word.text())
    number = word.text().isdigit() and all(state == ACTIVE for _, state in word.chars)
    return word.opaque or not number


def split_words(text, strict=False):
    """Return the words of one command, including the targets of redirections.

    With strict, raise UnexpectedSyntax when bash would find something else, such as a
    second command.
    """
    words = []
    word = None
    in_double = False
    after_redirection = False
    redirection = None
    after_copy = False
    index = 0
    while index < len(text):
        char = text[index]
        if char in _SEPARATORS and not in_double:
            if char in "<>" and text[index + 1 : index + 2] == "(":
                if word is not None:
                    raise UnexpectedSyntax(text)
                word = Word()
                word.redirection = after_redirection
                after_redirection = False
                word.opaque = True
                end = _skip_substitution(text, index)
                word.substitutions.append(_substituted_line(text, index, end, False))
                index = end
                continue
            if word is not None:
                if char not in "<>" or _is_kept_before_redirection(word):
                    words.append(word)
                word = None
            if char in "<>":
                after_redirection = True
                redirection = index
            elif char == "&" and redirection == index - 1:  # as in 2>&1
                after_copy = True
            elif strict and char not in " \t":
                raise UnexpectedSyntax(text)
            index += 1
            continue
        if word is None:
            word = Word()
            word.redirection = after_redirection
            word.copy = after_copy
            after_redirection = after_copy = False

        if char == "\\":
            following = text[index + 1 : index + 2]
            if not following:
                raise UnpredictableWord(text)
            if in_double and following not in ("$", "`", '"', "\\"):
                word.chars.append((char, LITERAL))
                index += 1
            else:
                word.chars.append((following, LITERAL))
                word.quoted = True
                index += 2
        elif char == '"':
            in_double = not in_double
            word.quoted = True
            index += 1
        elif char == "'" and not in_double:
            end = text.find("'", index + 1)
            if end < 0:
                raise UnpredictableWord(text[index:])
            word.chars.extend((item, LITERAL) for item in text[index + 1 : end])
            word.quoted = True
            index = end + 1
        elif char == "$":
            index = _read_dollar(text, index, word, in_double)
        elif char == "`":
            word.opaque = True
            end = _skip_substitution(text, index)
            word.substitutions.append(_substituted_line(text, index, end, in_double))
            index = end
        else:
            word.chars.append((char, LITERAL if in_double else ACTIVE))
            index += 1
    if in_double:
        raise UnpredictableWord(text)
    if word is not None:
        words.append(word)
    if strict:
        for word in words:
            # Bash expands the word of >&word twice.
            if word.copy and (word.opaque or not _PLAIN.fullmatch(word.text())):
                raise UnexpectedSyntax(text)
    return words


def literal_words(command):
    """Return the words of a command without their quotes, for what lshell runs itself."""
    try:
        words = split_words(command)
    except UnpredictableWord:
        words = []
    if not words or any(
        word.opaque or word.process_number or word.redirection for word in words
    ):
        return shlex.split(command, posix=True)
    return [word.text() for word in words]


def _sequence(text):
    """Return the items of {1..3} or {a..c}, or None."""
    match = _SEQUENCE.fullmatch(text)
    if not match:
        return None
    first, last, first_letter, last_letter, step = match.groups()
    width = 0
    if first is None:
        start, end = ord(first_letter), ord(last_letter)
    else:
        start, end = int(first), int(last)
        if any(re.match(r"[+-]?0\d", item) for item in (first, last)):
            width = max(len(first), len(last))
    step = abs(int(step)) if step and int(step) else 1
    if abs(end - start) // step >= MAX_WORDS:
        raise UnpredictableWord(text)
    values = range(start, end + 1, step) if start <= end else range(start, end - 1, -step)
    if first is None:
        return [chr(value) for value in values]
    return [str(value).zfill(width) for value in values]


def _brace_options(chars, start):
    """Return (end, options) for the group that starts here, or None."""
    depth = 0
    commas = []
    for index in range(start, len(chars)):
        char, state = chars[index]
        if state != ACTIVE:
            continue
        if char == "{":
            depth += 1
        elif char == "," and depth == 1:
            commas.append(index)
        elif char == "}":
            depth -= 1
            if depth:
                continue
            if commas:
                limits = [start] + commas + [index]
                return index, [
                    chars[left + 1 : right] for left, right in zip(limits, limits[1:])
                ]
            body = chars[start + 1 : index]
            if all(state == ACTIVE for _, state in body):
                items = _sequence("".join(char for char, _ in body))
                if items is not None:
                    return index, [[(char, LITERAL) for char in item] for item in items]
            return None
    return None


def _expand_braces(chars):
    """Expand {a,b} and {1..3}."""
    pending = [(chars, 0)]
    result = []
    while pending:
        current, position = pending.pop()
        for start in range(position, len(current)):
            if current[start] != ("{", ACTIVE):
                continue
            group = _brace_options(current, start)
            if group is None:
                continue
            end, options = group
            for option in reversed(options):
                pending.append((current[:start] + option + current[end + 1 :], start))
            break
        else:
            result.append(current)
        if len(pending) + len(result) > MAX_WORDS:
            raise UnpredictableWord("".join(char for char, _ in chars))
    return result


def _replace_tilde(chars, position):
    """Replace the "~" or "~user" at this position by the home directory."""
    end = position
    while end < len(chars) and chars[end][0] != "/":
        if position and chars[end] == (":", ACTIVE):
            break
        end += 1
    if any(state != ACTIVE for _, state in chars[position:end]):
        return chars
    prefix = "".join(char for char, _ in chars[position:end])
    if prefix[1:2] in ("+", "-") or prefix[1:2].isdigit():
        raise UnpredictableWord(prefix)
    directory = os.path.expanduser(prefix)
    if directory == prefix:
        return chars
    return chars[:position] + [(char, LITERAL) for char in directory] + chars[end:]


def _expand_tilde(chars):
    """Return what the word can be once "~" is expanded.

    Bash also expands it in NAME=~ and after ":" there, but the exact cases depend on
    quotes and versions: all the readings are returned.
    """
    if chars[:1] == [("~", ACTIVE)]:
        return [_replace_tilde(chars, 0)]
    readings = [chars]
    everything = chars
    if re.match(r"[A-Za-z_][A-Za-z0-9_]*=", "".join(char for char, _ in chars)):
        for index in range(len(chars) - 1, 0, -1):
            if chars[index] == ("~", ACTIVE) and chars[index - 1][0] in ("=", ":"):
                readings.append(_replace_tilde(chars, index))
                everything = _replace_tilde(everything, index)
        readings.append(everything)
    return readings


def _bracket(chars, start):
    """Return (end, pattern) for the [...] that starts here, or None."""
    index = start + 1
    negated = index < len(chars) and chars[index] in (("!", ACTIVE), ("^", ACTIVE))
    if negated:
        index += 1
    first = index
    while index < len(chars):
        char, state = chars[index]
        if char == "/":
            return None
        if (char, state) == ("]", ACTIVE) and index > first:
            body = chars[first:index]
            text = "".join(char for char, _ in body)
            special = any(char in "-!^[]\\" and state == LITERAL for char, state in body)
            if special or re.search(r"\[[:.=]", text):
                raise UnpredictableWord(text)
            if text[0] in "!^" and not negated:
                raise UnpredictableWord(text)
            return index, f"[{'!' if negated else ''}{text}]"
        index += 1
    return None


def _wildcard_pattern(chars):
    """Return the pattern for glob, or None when the word has no wildcard."""
    pattern = []
    found = False
    index = 0
    while index < len(chars):
        char, state = chars[index]
        if state == ACTIVE and char in "*?":
            found = True
            pattern.append(char)
        elif state == ACTIVE and char == "[" and _bracket(chars, index):
            found = True
            index, text = _bracket(chars, index)
            pattern.append(text)
        else:
            pattern.append(glob.escape(char))
        index += 1
    return "".join(pattern) if found else None


def _bash_skips_dots():
    """Return True when ".*" does not match ".." in bash (since 5.2)."""
    try:
        return (
            subprocess.call(
                ["bash", "-c", "shopt -q globskipdots"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            == 0
        )
    except OSError:
        return False


def _expand_wildcards(chars):
    """Return the names that match, or the word itself."""
    text = "".join(char for char, _ in chars)
    pattern = _wildcard_pattern(chars)
    if pattern is None:
        return [text]
    names = []
    for part in pattern.split("/"):
        if part.startswith(".") and part != ".." and fnmatch.fnmatchcase("..", part):
            if not _bash_skips_dots():
                raise UnpredictableWord(text)
    for name in glob.iglob(pattern):
        names.append(name)
        if len(names) > MAX_WORDS:
            raise UnpredictableWord(text)
    return names or [text]


def expand(word):
    """Return the arguments that a word can become."""
    if word.process_number and "/" in word.text():
        raise UnpredictableWord(word.text())
    arguments = []
    for chars in _expand_braces(word.chars):
        for reading in _expand_tilde(chars):
            arguments += _expand_wildcards(reading)
        if len(arguments) > MAX_WORDS:
            raise UnpredictableWord(word.text())
    return arguments
