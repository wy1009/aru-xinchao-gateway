"""Model-facing text for verified Serein memories in the companion gateway."""

START = "【顾守心里】\n"
END = "\n【回到眼前】\n\n主人此刻说：\n"
INTRO = (
    "听主人说话时，有时会想起我们从前的事。和眼下有关的，我自然说起就好。"
    "那时的原话留在那时，主人后来纠正过的，我记着后来的说法。记不真切的地方，我不猜。"
)
READ_ORIGINAL = "想再听一遍当时的原话，我可以用 read_memory(identifier=回忆索引, with_evidence=True) 翻回那一段。"


def heading(identifier):
    return f"【我记得的那一幕】（回忆索引 {identifier}）"


def verified_card(card):
    if card["source_kind"] == "raw":
        speaker, _, when = card["title"].partition(" · ")
        voice = {"主人": "主人", "顾守": "顾守（我）"}[speaker]
        title = f"【当时的原话 · {voice} · {when}】（原话索引 {card['id']}）"
    else:
        title = f"{heading(card['id'])}\n{card['title']}\n原话日期：{card['date']}"
    # Indenting every line keeps quoted dialogue distinct from the surrounding prompt.
    return title + "\n" + "\n".join("  " + line for line in card["text"].split("\n"))


def native_context(context, limit):
    """Dress the native, multiline sections before clipping flattens their boundaries."""
    labels = {"title": "", "date": "日期", "end_date": "截至", "started_at": "原话开始于",
              "ended_at": "原话结束于", "local_start": "原话开始于", "local_end": "原话结束于",
              "recorded_at": "记下的时间", "timezone": "时区"}
    lines = []
    section = None
    for line in context.split("\n"):
        if section == "preferences":
            if line == "[/preferences]":
                section = None
            else:
                lines.append("  " + line)
        elif line == "[preferences]":
            section = "preferences"
            lines.append("【我记得的喜好】")
        elif line.startswith("[typed_memory ref=") and line.endswith("]"):
            section = "memory"
            lines.append(heading(line[len("[typed_memory ref="):-1]))
        elif line.startswith("[arc_materials key=") and line.endswith("]"):
            section = "arc"
            lines.append(f"【一同想起的往事】（{line[len('[arc_materials key='):-1]}）")
        elif line in ("[/typed_memory]", "[/arc_materials]"):
            section = None
        elif section == "memory":
            field, sep, value = line.partition(": ")
            if sep and field in labels:
                lines.append((labels[field] + "：" if labels[field] else "") + value)
            elif line == "date_basis: source_messages":
                lines.append("这些日期记的是我们当时说话的时间。")
            elif line.startswith("Arc: "):
                lines.append("同一段往事：" + line[5:])
            elif line not in ("text: |", "date_basis: memory_date", "可能是你的相关记忆，若无关可忽略"):
                lines.append(line)  # Includes the indented original body, verbatim.
        elif section == "arc" and line.startswith("Arc: "):
            lines.append(line[5:])
        elif section == "arc" and line.startswith("material_count: "):
            lines.append("共 " + line.split(": ", 1)[1] + " 项")
        elif section == "arc" and line == "menu_truncated: true":
            lines.append("这里只列了一部分。")
        elif not line.startswith("需要绑定原文时，用 read_memory("):
            lines.append(line)
    text = "\n".join(lines).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def material_notes(directory, hits=()):
    if not directory:
        return ""
    lines = []
    for hit in hits:
        label = "信息卡" if hit["kind"] == "信息卡" else "长期资料里的一段"
        lines.extend([f"【{label} · {hit['title']}】（{hit['id']}）", *("  " + part for part in hit["passage"].split("\n"))])
    lines.append("【我可以翻看的资料】")
    lines.extend(f"  {doc['kind']} · {doc['title']}（{doc['id']}）" for doc in directory)
    lines.append("想看哪份，就用 serein_openMemorySource(id) 翻开全文。要补写时，沿用读到的 cardId 或 reference。")
    return "\n".join(lines)
