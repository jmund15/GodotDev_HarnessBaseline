"""PreToolUse floor guard: `mcp__godot__run_script` never runs a GDScript primitive godot-mcp-runtime 3.8 refused.

run_script runs agent-written GDScript inside the game with the user's permissions, beside the shell guards that
judge every Bash call. godot-mcp-runtime 3.8.0 refused a script holding a Tier 1 primitive (process exec,
environment mutation, project-settings and resource-pack writes, engine and reflection tampering, dynamic code,
non-literal load or call) even with GODOT_MCP_DISABLE_ELICITATION set; 4.0 removed that scan. This hook restores
that floor and nothing more: it ports 3.8.0's tokenizer (dist/utils/gdscript-scanner.js) and its Tier 1 rules
(dist/utils/run-script-policy.js, `policyRules`, lines 81-361), so a mention inside a comment or a string passes and
Tier 2 and Tier 3 primitives, which 3.8 ran under that setting, pass. One change to the tokenizer: a member chain
continues across a `\\` line continuation (`OS\\` then `.execute` on the next line), which GDScript reads as one
expression and 3.8.0 split. Like the original it is an accident guard, not a sandbox: an alias
(`var f = OS; f.execute(...)`) is invisible to it.

Class: floor. A payload it cannot read or scan is denied. Home: rules/godot_files.md §MCP tools.
Proof: tests/test_godot_run_script_guard.py.
"""
import json
import sys

HOME = "rules/godot_files.md §MCP tools"
NEXT = ("Rewrite the script to act only through scene_tree (node properties and direct method calls), "
        "and run OS-level work through Bash, where the shell guards judge it.")

# (chain, bare, argument kind, reason): 3.8.0 run-script-policy.js Tier 1 rows in table order. `bare` is
# matchAsBareIdentifier; an argument kind limits the rule to that classification of the call's first argument.
TIER1 = (
    (("OS", "execute"), False, None, "OS.execute can run arbitrary OS commands"),
    (("OS", "create_process"), False, None, "OS.create_process spawns external processes"),
    (("OS", "execute_with_pipe"), False, None, "OS.execute_with_pipe spawns external processes"),
    (("OS", "shell_open"), False, None, "OS.shell_open hands a path to the host shell"),
    (("OS", "kill"), False, None, "OS.kill terminates external processes"),
    (("OS", "set_environment"), False, None, "OS.set_environment mutates the process environment"),
    (("OS", "unset_environment"), False, None, "OS.unset_environment mutates the process environment"),
    (("OS", "set_restart_on_exit"), False, None, "OS.set_restart_on_exit changes process restart behavior"),
    (("ProjectSettings", "load_resource_pack"), False, None,
     "ProjectSettings.load_resource_pack mounts arbitrary PCK files"),
    (("ProjectSettings", "save"), False, None, "ProjectSettings.save writes a new project.godot"),
    (("ProjectSettings", "save_custom"), False, None, "ProjectSettings.save_custom writes a project.godot variant"),
    (("Engine", "get_singleton"), False, None, "Engine.get_singleton can return user-mutable global state"),
    (("Engine", "register_singleton"), False, None, "Engine.register_singleton injects global state"),
    (("Engine", "register_script_language"), False, None, "Engine.register_script_language extends the runtime"),
    (("ClassDB", "instantiate"), False, None, "ClassDB.instantiate can construct any registered class by name"),
    (("ClassDB", "class_call_static"), False, None,
     "ClassDB.class_call_static invokes arbitrary static methods by name"),
    (("Object", "set_script"), False, None, "set_script attaches arbitrary code to an object"),
    (("Node", "set_script"), False, None, "set_script attaches arbitrary code to a node"),
    (("Callable",), True, None,
     'Callable(target, "method") constructs runtime dynamic dispatch that bypasses static analysis'),
    (("Expression",), False, None, "Expression evaluates arbitrary GDScript expressions at runtime"),
    (("str_to_var",), True, None, "str_to_var deserializes GDScript values, including code-bearing types"),
    (("bytes_to_var_with_objects",), True, None, "bytes_to_var_with_objects deserializes objects, including scripts"),
    (("ConfigFile", "load"), False, None, "ConfigFile.load can pull in attacker-controlled config"),
    (("ConfigFile", "load_encrypted"), False, None,
     "ConfigFile.load_encrypted decrypts and loads attacker-controlled data"),
    (("ConfigFile", "parse"), False, None, "ConfigFile.parse evaluates arbitrary config strings"),
    (("load",), True, "nonliteral", "load() with a non-literal path can be redirected to any resource"),
    (("preload",), True, "nonliteral", "preload() with a non-literal path can be redirected"),
    (("ResourceLoader", "load"), False, "nonliteral", "ResourceLoader.load with a non-literal path can be redirected"),
    (("Object", "call"), False, "nonliteral", "Object.call with a non-literal method name is a dynamic dispatch"),
    (("Object", "callv"), False, "nonliteral", "Object.callv with a non-literal method name is a dynamic dispatch"),
    (("OS", "call"), False, "nonliteral", "OS.call with a non-literal method name bypasses the OS.* allowlist"),
    (("Engine", "call"), False, "nonliteral",
     "Engine.call with a non-literal method name bypasses the Engine.* allowlist"),
    (("ClassDB", "call"), False, "nonliteral",
     "ClassDB.call with a non-literal method name bypasses the ClassDB.* allowlist"),
    (("ProjectSettings", "call"), False, "nonliteral",
     "ProjectSettings.call with a non-literal method name bypasses the ProjectSettings.* allowlist"),
)


def _ident_start(c):
    return "a" <= c <= "z" or "A" <= c <= "Z" or c == "_"


def _ident_part(c):
    return _ident_start(c) or "0" <= c <= "9"


def _skip_ws_and_newlines(src, pos, line):
    n = len(src)
    while pos < n:
        c = src[pos]
        if c in " \t":
            pos += 1
        elif c == "\n":
            pos += 1
            line += 1
        elif c == "\r":
            pos += 1
            if pos < n and src[pos] == "\n":
                pos += 1
            line += 1
        elif c == "\\":
            j = pos + 1
            while j < n and src[j] in " \t":
                j += 1
            if j < n and src[j] in "\n\r":
                pos = j
                continue
            break
        else:
            break
    return pos, line


def _skip_quoted(src, i, quote, escapes, stop_at_cr):
    """Index past a one-line quoted run that starts after its opening quote. 3.8.0 reads a backslash escape in a
    string and a `^"..."` name, never in a `$"..."` path, and stops a plain string at `\\r` as well as `\\n`."""
    n = len(src)
    while i < n and src[i] != quote and src[i] != "\n" and not (stop_at_cr and src[i] == "\r"):
        if escapes and src[i] == "\\" and i + 1 < n:
            i += 2
            continue
        i += 1
    if i < n and src[i] == quote:
        i += 1
    return i


def tokenize(src):
    """3.8.0 `tokenize`: (kind, text, chain, line) tuples; comments and string contents are dropped."""
    tokens = []
    n = len(src)
    i = 0
    line = 1
    while i < n:
        ch = src[i]
        if ch == "\n" or ch == "\r":
            tokens.append(("newline", "\n", None, line))
            i += 1
            if ch == "\r" and i < n and src[i] == "\n":
                i += 1
            line += 1
            continue
        if ch in " \t":
            i += 1
            continue
        if ch == "\\":
            j = i + 1
            while j < n and src[j] in " \t":
                j += 1
            if j < n and src[j] in "\n\r":
                i = j + 1
                if i < n and src[j] == "\r" and src[i] == "\n":
                    i += 1
                line += 1
                continue
            tokens.append(("other", "\\", None, line))
            i += 1
            continue
        if ch == "#":
            while i < n and src[i] not in "\n\r":
                i += 1
            continue
        if ch in "\"'":
            start = line
            if i + 2 < n and src[i + 1] == ch and src[i + 2] == ch:
                i += 3
                while i < n:
                    if src[i] == "\\" and i + 1 < n:
                        if src[i + 1] == "\n":
                            line += 1
                        i += 2
                        continue
                    if src[i] == "\n":
                        line += 1
                        i += 1
                        continue
                    if src[i] == ch and i + 2 < n and src[i + 1] == ch and src[i + 2] == ch:
                        i += 3
                        break
                    i += 1
                tokens.append(("string", "<triple-string>", None, start))
                continue
            i = _skip_quoted(src, i + 1, ch, escapes=True, stop_at_cr=True)
            tokens.append(("string", "<string>", None, start))
            continue
        if ch == "$" or ch == "^":
            start = line
            i += 1
            if i < n and src[i] in "\"'":
                i = _skip_quoted(src, i + 1, src[i], escapes=(ch == "^"), stop_at_cr=False)
            elif ch == "$":
                while i < n and (_ident_part(src[i]) or src[i] in "/\\"):
                    i += 1
            else:
                while i < n and _ident_part(src[i]):
                    i += 1
            tokens.append(("string", "<path>", None, start))
            continue
        if "0" <= ch <= "9":
            start_i = i
            while i < n and ("0" <= src[i] <= "9" or src[i] in "._"):
                i += 1
            if i < n and src[i] in "eE":
                i += 1
                if i < n and src[i] in "+-":
                    i += 1
                while i < n and "0" <= src[i] <= "9":
                    i += 1
            tokens.append(("number", src[start_i:i], None, line))
            continue
        if _ident_start(ch):
            start = line
            j = i
            while i < n and _ident_part(src[i]):
                i += 1
            chain = [src[j:i]]
            while i < n:
                dot, dot_line = _skip_ws_and_newlines(src, i, line)
                if dot >= n or src[dot] != ".":
                    break
                seg, seg_line = _skip_ws_and_newlines(src, dot + 1, dot_line)
                if seg >= n or not _ident_start(src[seg]):
                    break
                k = seg
                while k < n and _ident_part(src[k]):
                    k += 1
                chain.append(src[seg:k])
                i = k
                line = seg_line
            if len(chain) > 1:
                tokens.append(("memberChain", ".".join(chain), tuple(chain), start))
            else:
                tokens.append(("identifier", chain[0], None, start))
            continue
        if ch in "()[],=":
            tokens.append(("punct", ch, None, line))
        else:
            tokens.append(("other", ch, None, line))
        i += 1
    return tokens


def _first_argument(tokens, open_paren):
    """3.8.0 `classifyFirstArgument`: 'none', 'literal' (one string token) or 'nonliteral'."""
    depth = 0
    collected = []
    for kind, text, _chain, _line in tokens[open_paren + 1:]:
        if kind == "newline":
            continue
        if kind == "punct":
            if text in "([":
                depth += 1
            elif text == ")":
                if depth == 0:
                    break
                depth -= 1
            elif text == "]":
                depth = max(depth - 1, 0)
            elif text == "," and depth == 0:
                break
        collected.append(kind)
    if not collected:
        return "none"
    if collected == ["string"]:
        return "literal"
    return "nonliteral"


def _open_paren(tokens, i):
    for j in range(i + 1, len(tokens)):
        kind, text = tokens[j][0], tokens[j][1]
        if kind == "newline":
            continue
        return j if kind == "punct" and text == "(" else -1
    return -1


def _matches(token, chain, bare):
    kind, text, tok_chain, _line = token
    if bare and len(chain) == 1 and kind == "identifier" and text == chain[0]:
        return True
    if len(chain) == 1:
        if kind == "identifier":
            return text == chain[0]
        return kind == "memberChain" and tok_chain[0] == chain[0]
    return kind == "memberChain" and tok_chain[:len(chain)] == chain


def findings(source):
    """`line N <token>: <reason>` for each token a 3.8.0 Tier 1 rule matched, in source order."""
    tokens = tokenize(source)
    found = []
    for i, token in enumerate(tokens):
        if token[0] not in ("identifier", "memberChain"):
            continue
        for chain, bare, argument, reason in TIER1:
            if not _matches(token, chain, bare):
                continue
            if argument:
                paren = _open_paren(tokens, i)
                if paren == -1 or _first_argument(tokens, paren) != argument:
                    continue
            found.append(f"line {token[3]} {token[1]}: {reason}")
            break
    return found


def verdict(payload):
    if payload.get("tool_name") != "mcp__godot__run_script":
        return None
    source = (payload.get("tool_input") or {}).get("script")
    if not isinstance(source, str):
        return f"run_script carries no readable script, so this guard cannot scan it ({HOME}). {NEXT}"
    hits = findings(source)
    if not hits:
        return None
    return ("run_script holds a primitive godot-mcp-runtime 3.8 refused, which would run with the user's "
            f"permissions outside the shell guards ({HOME}): " + "; ".join(hits) + ". " + NEXT)


def main():
    try:
        payload = json.loads(sys.stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("the payload is not a JSON object")
        reason = verdict(payload)
    except Exception as exc:
        reason = f"the run_script guard could not read the call ({exc}) ({HOME}). {NEXT}"
    if reason:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
