"""Place Serein source material in Aru's per-turn environment message."""
import json


FIELD = "memory.recall.recollections: |"
END = "</environment>"


def environment_text(message):
    if message.get("role") != "user":
        return ""
    content = message.get("content")
    if isinstance(content, list) and len(content) == 1:
        part = content[0]
        if isinstance(part, dict) and part.get("type") in ("text", "input_text"):
            content = part.get("text")
    if not isinstance(content, str) or not content.lstrip().startswith("<environment>"):
        return ""
    return content


def header(text):
    lines = text.strip().splitlines()
    if (len(lines) < 3 or lines[0] != "<environment>" or lines[-1] != END
            or END in text.strip()[:-len(END)]):
        return ""
    return lines[2] if lines[1].startswith("runtime.current_message_time:") else lines[1]


def is_aru_environment(message):
    return header(environment_text(message)).startswith(("aru.feature_slice:", "collaborator.identity:"))


def turn_environment(messages, index):
    if index is None:
        return None
    # Aru may append a fresh environment on a tool continuation. Only cross
    # tool traffic in the forward direction, never a preceding turn's reply.
    candidate = None
    for following in (False, True):
        positions = range(index + 1, len(messages)) if following else range(index - 1, -1, -1)
        for pos in positions:
            message = messages[pos]
            role = message.get("role")
            if role in ("developer", "system"):
                continue
            if following and (role in ("tool", "function") or (role == "assistant"
                    and (message.get("tool_calls") or message.get("function_call")))):
                continue
            text = environment_text(message)
            kind = header(text)
            if kind.startswith("aru.feature_slice:") or kind == FIELD:
                if "\nmemory.recall.cross_conversation.raw_quotes:" in text:
                    return pos
                if candidate is None:
                    candidate = pos
            elif not kind.startswith("collaborator.identity:"):
                break
    return candidate


def recall_field(text):
    """Read the final indented field without treating embedded text as other fields."""
    body, end, _ = text.rstrip().rpartition("\n" + END)
    if not end:
        return ""
    _, found, value = body.rpartition("\n" + FIELD + "\n")
    if found and all(line.startswith("  ") for line in value.split("\n")):
        return "\n".join(line[2:] for line in value.split("\n"))
    return ""


def inject(messages, context, index):
    if not context or index is None or messages[index].get("role") != "user":
        return messages
    # Prevent quoted closing tags from terminating the enclosing environment.
    quoted = context.replace(END, "&lt;/environment&gt;")
    field = FIELD + "\n" + "\n".join("  " + line for line in quoted.split("\n"))
    pos = turn_environment(messages, index)
    if pos is None:
        envelope = {"role": "user", "content": "<environment>\n" + field + "\n" + END}
        return [*messages[:index], envelope, *messages[index:]]
    message = messages[pos]
    prefix, _, suffix = environment_text(message).rpartition(END)
    # A client or retry may present an already enriched envelope.
    old = recall_field(environment_text(message))
    if old:
        prefix = prefix.rsplit("\n" + FIELD + "\n", 1)[0] + "\n"
    text = prefix + field + "\n" + END + suffix
    content = message["content"]
    if isinstance(content, list):
        content = [{**content[0], "text": text}]
    else:
        content = text
    return [*messages[:pos], {**message, "content": content}, *messages[pos+1:]]


def recalled_context(entries, split_legacy):
    for _, role, label, text in entries:
        if role != "user":
            continue
        kind = label.split(" · ", 1)[0]
        if kind == "本轮环境":
            if text.startswith("["):
                text = environment_text({"role": role, "content": json.loads(text)})
            return recall_field(text)
        if kind == "本轮":
            context, _ = split_legacy(text)
            if context:
                return context
    return ""
