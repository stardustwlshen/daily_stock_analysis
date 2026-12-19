"""Render the watchlist/discovery edition for Feishu group chats."""

import json
import re
from copy import deepcopy
from datetime import date


def literal(value):
    """Escape data before embedding it in Feishu Markdown, including mentions."""
    return str(value or "").translate({ord(c): f"&#{ord(c)};" for c in "&<>*_~[]()#`\\!"})


def md(content, size="normal"):
    return {"tag": "markdown", "content": content, "text_size": size}


def panel(title, lines):
    return {
        "tag": "collapsible_panel", "expanded": False,
        "header": {"title": md(title), "icon_position": "right",
                   "icon": {"tag": "standard_icon", "token": "down-small-ccm_outlined"},
                   "icon_expanded_angle": 180},
        "elements": [md(line) for line in lines], "vertical_spacing": "8px", "padding": "8px",
    }


def analysis_lines(row):
    if not row.get("valid"):
        return ["本期个股解读待补。"]
    sections = [("主要风险", row.get("risk")), ("下个交易日", row.get("watch"))]
    priority = {"经营现金流": 0, "同比核对": 1, "盘中核对": 2}
    details = sorted(row.get("details", []), key=lambda item: priority.get(item["label"], 3))
    sections.extend((item["label"], item["text"]) for item in details)
    # The cover already shows the first 90 characters of the thesis.
    if len(row.get("thesis") or "") > 90:
        sections.append(("模型判断", row["thesis"]))
    body = [f"**{literal(label)}**　{literal(value[:150])}" for label, value in sections if value]
    lines = ["\n\n".join(body)] if body else []
    if row.get("plan_lines"):
        lines.insert(0, literal("\n".join(row["plan_lines"])))
    if row.get("range_mark"):
        lines.append(literal(row["range_mark"]))
    if len(row.get("trail", [])) > 1:
        lines.append("此前量价复查\n" + literal("\n".join(row["trail"][1:])))
    if row.get("report"):
        lines.append(f"[{literal(row['report']['title'])}]({row['report']['url']})")
    for filing in row.get("filings", [])[:2]:
        url = filing["url"].replace("(", "%28").replace(")", "%29")
        lines.append(f"[{literal(filing['title'])}]({url})")
    return lines or ["本期暂无更多观察条件。"]


def observation_lines(row):
    if row.get("shifts"):
        yield md("**改判**　" + literal(" · ".join(row["shifts"])))
    if row.get("trail"):
        yield md("**回看**　" + literal(row["trail"][0]))
    if row.get("question"):
        yield md(literal(row["question"]))


def simulation_panels(groups):
    for offset in range(0, len(groups), 6):
        batch = groups[offset:offset+6]
        rows = []
        for group in batch:
            lines = [f"**{literal(group['name'])}**　{literal(group['code'])} · {literal(group['scope'])}"]
            for entry in group["entries"]:
                lines.append(literal(entry["line"]))
                if entry.get("why"):
                    lines.append("原判断　" + literal(entry["why"]))
            rows.append("\n".join(lines))
        yield panel(f"模拟观察 · 试买 {len(batch)} 只", rows)


def source_links(code):
    if not re.fullmatch(r"[0-9]{6}", code):
        return []
    return [f"[公司经营资料](https://basic.10jqka.com.cn/{code}/operate.html)　"
            f"[公司公告](https://data.eastmoney.com/notices/stock/{code}.html)"]


def price(value):
    return f"{value:.2f} 元" if value is not None else "收盘价待补"


def update_text(item):
    title = literal(item["title"])
    text = literal(item["text"])
    if item.get("url"):
        text = f"[{text}]({item['url']})"
    suffix = "\n" + literal(item["question"]) if item.get("question") else ""
    return f"{title}　{text}{suffix}"


def source_panel(group):
    lines = [f"[{v['date'][5:]} {literal(v['kind'])}]({v['url']})　{literal(v['text'])}"
             for v in group["items"]]
    if group["check"]:
        lines.append("**待验证**　" + literal(group["check"]))
    if group["missing"]:
        lines.append("本期未取全　" + literal("、".join(group["missing"])))
    return panel(f"{literal(group['name'])} · 公开资料 {len(group['items'])} 条", lines)


def build_cards(day, watch, picks, notes, tracking, labels, source, *, edition=None):
    """Keep issues with long watchlists inside Feishu's per-card size limits."""
    edition = edition or {}
    trade_day = date.fromisoformat(day)
    chunks = [watch[i:i + 3] for i in range(0, len(watch), 3)] or [[]]
    cards = []
    for index, chunk in enumerate(chunks):
        elements, discovery = [], []
        if index == 0:
            focus = []
            featured = edition.get("featured") or []
            if edition.get("trials"):
                focus.append(md("**今日建议**　" + literal(edition["trials"])))
            if edition.get("paper"):
                focus.append(md("**双账户模拟**\n" + literal(edition["paper"])))
            if edition.get("next_day") or edition.get("simulations"):
                when = edition["next_day"][5:] if edition.get("next_day") else "交易日待核"
                focus.append(md(f"下次复查 {when} · 放量指超过本期五日均量 · 5 / 20 / 60 日试买仅作模拟", "notation"))
            if edition.get("replay"):
                focus.append(md("历史样报复盘 · 不计入群发成绩", "notation"))
            updates = edition.get("updates", [])
            prominent = edition.get("prominent", min(len(updates), 2))
            if prominent:
                focus.append(md("**本期变化**", "heading-3"))
                focus.extend(md(update_text(item)) for item in updates[:prominent])
            if chunk and focus:
                elements.extend(focus)
                focus = []
            if featured:
                focus.append(md(f"**往期跟踪**　{edition['count_tracking']} 只 · 次日开盘起", "heading-3"))
                for t in featured:
                    label = t.get("level", "待核")
                    if t.get("revised"):
                        label = t["previous"] + "→" + label
                    cur = t.get("current")
                    gain = (f"{cur['return_pct']:+.2f}%　超额{cur['excess_return_pct']:+.2f}个百分点"
                            if cur else "价格待核")
                    focus.append(md(f"**{literal(t['name'])}**　{literal(label)}"))
                    text = f"{t['signal'][5:]}　{t['original']} · T+{t['age']}　{t.get('why', '')}"
                    focus.append(md(literal(text), "notation"))
                    if t.get("next_check"):
                        focus.append(md("**下一步**　" + literal(t["next_check"])))
                    if t.get("fresh") and not t.get("highlighted"):
                        a = t["headline"]
                        focus.append(md(f"[{literal(a['title'][:58])}]({a['url']})"))
                    detail = [t.get("observation"), t.get("timeline"), t.get("thesis"), t.get("watch"),
                              gain, t.get("turn"), t.get("nodes")]
                    if t.get("max_dd") is not None and t.get("close") is not None:
                        detail.insert(0, f"开盘 {t['entry']:.2f} → 最新 {t['close']:.2f} 元 · 最大回撤 {t['max_dd']:.2f}%")
                    if t.get("missing"):
                        detail.append("待补 " + "、".join("T+" + str(h) for h in t["missing"]))
                    if any(detail):
                        focus.append(panel(f"{literal(t['name'])} · 历次表现",
                                           [literal(v) for v in detail if v]))
            elif edition.get("headline"):
                focus.append(md("**" + literal(edition["headline"]) + "**", "heading-3"))
            focus.append(md(f"**今日发现**　{len(picks)} 只", "heading-3"))
            groups = [focus]
            for i, pick in enumerate(picks):
                if i and encoded_size(focus) > 9000:
                    # Allow pagination at a stock boundary, never inside its receipt markers.
                    focus = [md("**今日发现 · 续**", "heading-3")]
                    groups.append(focus)
                name = literal(pick["name"])
                label = pick.get("advice") or labels[pick["strategy"]]
                if pick.get("score") is not None:
                    label += f" {pick['score']:.0f}分"
                analysis = pick["analysis"]
                focus.append(md(f"**{name}**　{price(pick.get('price'))}　"
                                f"<text_tag color='indigo'>{literal(label)}</text_tag>"))
                if analysis.get("plan_mark"):
                    focus.append(md(literal(analysis["plan_mark"])))
                focus.extend(observation_lines(analysis))
                if analysis.get("challenge"):
                    focus.append(md("**财报核对**　" + literal(analysis["challenge"])))
                focus.append(md(" · ".join(literal(t) for t in (
                    pick.get("industry") or "行业待核", pick.get("business") or "主营资料待核"))))
                if analysis.get("thesis"):
                    focus.append(md(literal(analysis["thesis"][:90])))

                stats = [f"{labels[pick['strategy']]}第 {pick['rank']} 名"]
                if pick.get("reason"):
                    stats = [literal(pick["reason"])]
                if pick.get("pool") is not None and pick.get("eligible") is not None:
                    stats.append(f"{pick['pool']:,} 只中有 {pick['eligible']:,} 只入围")
                if pick.get("pe") is not None:
                    stats.append(f"市盈率 {pick['pe']:.1f} 倍")
                if pick.get("pb") is not None:
                    stats.append(f"市净率 {pick['pb']:.2f} 倍")
                focus.append(panel(f"查看{name}分析", [f"**入选依据**　{literal(pick['code'])}\n" + " · ".join(stats),
                                                     *analysis_lines(analysis), *source_links(pick["code"])]))
            if not picks:
                focus.append(md("本期没有新增候选。"))
            focus.extend(md(literal(note), "notation") for note in notes)
            if edition.get("excluded"):
                focus.append(panel("未入选的原因", [literal(s) for s in edition["excluded"]]))
            # Keep the self-selected names ahead of the discovery list in full issues.
            destination = discovery if elements else elements
            for group in groups:
                destination.append({"tag": "column_set", "columns": [{
                    "tag": "column", "width": "weighted", "weight": 1, "background_style": "indigo-50",
                    "padding": "12px", "vertical_spacing": "8px", "elements": group,
                }]})
            for offset in range(prominent, len(updates), 10):
                batch = updates[offset:offset+10]
                destination.append(panel(f"本期变化 · 另有 {len(batch)} 项", [update_text(u) for u in batch]))

        elements.append(md(f"**自选跟踪**　{len(watch)} 只　<font color='grey'>点股票名看分析</font>", "heading-3"))
        if not chunk:
            elements.append(md("当前自选名单为空。"))
        for stock in chunk:
            change = stock.get("change")
            quote = price(stock.get("price"))
            if change is not None:
                quote += f"　{change:+.2f}%"
            if stock.get("thesis"):
                info_summary = literal(stock["thesis"][:95])
            else:
                info_summary = ""
            info = [literal(stock["code"])]
            if stock.get("valid") and stock.get("advice"):
                info.append(literal(stock["advice"]))
            if stock.get("changed"):
                info.append("上期" + literal(stock["previous"]))
            if stock.get("hits"):
                info.append("命中" + "、".join(literal(tag) for tag in stock["hits"]))
            elements.append(md(f"**{literal(stock['name'])}**　{quote}\n" + info_summary))
            if stock.get("plan_mark"):
                elements.append(md(literal(stock["plan_mark"])))
            elements.extend(observation_lines(stock))
            if stock.get("challenge"):
                elements.append(md("**财报核对**　" + literal(stock["challenge"])))
            elements.append(panel(f"查看{literal(stock['name'])}依据",
                                  [" · ".join(info), *analysis_lines(stock), *source_links(stock["code"])]))

        elements.extend(discovery)
        if index == 0:
            elements.extend(simulation_panels(edition.get("simulations", [])))
        if index == len(chunks) - 1:
            if edition.get("research"):
                elements.append(md("**调研与产业跟踪**　按披露日列示。产业链公司仅作行业参照，未确认供销关系。", "notation"))
                elements.extend(source_panel(g) for g in edition["research"])
            grade = edition.get("assessment") or {}
            reviews = grade.get("changes", [])
            for offset in range(0, len(reviews), 10):
                batch = reviews[offset:offset+10]
                elements.append(panel(f"投资建议复盘 · {len(batch)} 笔", [literal("\n\n".join(batch))]))
            if grade:
                label = f"建议成绩 · 已评 {grade['count']} 笔 · 跟踪 {grade['waiting']} 笔"
                if grade["missing"]:
                    label += f" · 待补 {grade['missing']} 笔"
                elements.append(panel(label, [literal(s) for s in grade["scores"]]+[grade["guide"]]))
            screened = grade.get("screened", [])
            for offset in range(0, len(screened), 12):
                elements.append(panel("模型筛掉的机会", [literal(s) for s in screened[offset:offset+12]]))
            events = edition.get("events", [])
            active = edition.get("compact", edition.get("active", []))
            for offset in range(0, len(events), 12):
                batch = events[offset:offset+12]
                elements.append(panel(f"节点复盘与补录 · {len(batch)} 项",
                                      ["\n\n".join(literal(s) for s in batch)]))
            for offset in range(0, len(active), 18):
                batch = active[offset:offset+18]
                lines = [" · ".join(filter(None, (r["line"], r.get("observation"), r.get("timeline"), r.get("nodes"))))
                         for r in batch]
                elements.append(panel(f"往期跟踪 · {len(batch)} 条", [literal("\n".join(lines))]))
            if edition.get("weekly"):
                elements.append(panel("每周复盘 · 策略与模拟试买", ["\n".join(literal(s) for s in edition["weekly"])]))
            elements.append(md(f"[规则榜]({source}) · 超额对比沪深300 · 跟踪强度按行情与公开资料更新，"
                               "原评为模型意见。选股跟踪未扣费，建议另计模拟成本。", "notation"))
        weekday = "一二三四五六日"[trade_day.weekday()]
        cards.append({"schema": "2.0", "config": {"width_mode": "default"},
                      "header": {"template": "indigo", "title": {"tag": "plain_text", "content": "A 股收盘观察"},
                                 "subtitle": {"tag": "plain_text", "content": day}},
                      "body": {"padding": "12px", "vertical_spacing": "8px", "elements": elements}})
    pages = []
    for card in cards:
        # Split before shortening. Additional references should not discard existing analysis.
        page = deepcopy(card)
        page["body"]["elements"] = []
        elements = card["body"]["elements"]
        for index, elem in enumerate(elements):
            items = page["body"]["elements"]
            size = encoded_size(elem)
            if elem.get("content", "").startswith("**调研与产业跟踪**"):
                size += sum(encoded_size(f) for f in elements[index+1:index+1+len(edition["research"])])
            if items and encoded_size(page) + size > 26000:
                pages.append(page)
                page = deepcopy(card)
                page["body"]["elements"] = []
            page["body"]["elements"].append(elem)
        pages.append(page)
    for i, page in enumerate(pages, 1):
        fit_card(page)
        pos = f"　{i}/{len(pages)}" if len(pages) > 1 else ""
        page["header"]["subtitle"]["content"] = f"{day}　周{weekday}{pos}"
    return pages


def encoded_size(obj):
    return len(json.dumps(obj, ensure_ascii=False).encode("utf-8"))


def fit_card(card):
    """Preserve all outcomes in large issues, shorten long prose before sending."""
    elements = card["body"]["elements"]

    def walk(elems):
        for el in elems:
            if el["tag"] == "column_set":
                yield from walk(el["columns"][0]["elements"])
            if el["tag"] == "collapsible_panel":
                yield el

    for limit in (740, 540, 440, 320, 230):
        if encoded_size(card) <= 26000:
            return
        for group in walk(elements):
            for item in group["elements"]:
                value = item["content"]
                if value.startswith("**") and len(value) > limit:
                    end = value.rfind("\n\n", 0, limit)
                    item["content"] = (value[:end] if end > 0 else re.sub(r"&#?\d*$", "", value[:limit])) + "…"
