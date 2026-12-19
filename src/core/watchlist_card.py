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
    sections = [("模型判断", row.get("thesis")), ("主要风险", row.get("risk")),
                ("下个交易日", row.get("watch"))]
    sections.extend((item["label"], item["text"]) for item in row.get("details", []))
    body = [f"**{literal(label)}**　{literal(value[:150])}" for label, value in sections if value]
    lines = ["\n\n".join(body)] if body else []
    for filing in row.get("filings", [])[:2]:
        url = filing["url"].replace("(", "%28").replace(")", "%29")
        lines.append(f"[{literal(filing['title'])}]({url})")
    return lines or ["本期暂无更多观察条件。"]


def source_links(code):
    if not re.fullmatch(r"[0-9]{6}", code):
        return []
    return [f"[公司经营资料](https://basic.10jqka.com.cn/{code}/operate.html)　"
            f"[公司公告](https://data.eastmoney.com/notices/stock/{code}.html)"]


def price(value):
    return f"{value:.2f} 元" if value is not None else "收盘价待补"


def build_cards(day, watch, picks, notes, tracking, labels, source, *, edition=None):
    """Keep issues with long watchlists inside Feishu's per-card size limits."""
    edition = edition or {}
    trade_day = date.fromisoformat(day)
    chunks = [watch[i:i + 3] for i in range(0, len(watch), 3)] or [[]]
    cards = []
    for index, chunk in enumerate(chunks):
        elements = []
        if index == 0:
            focus = []
            if edition.get("headline"):
                focus.append(md("**" + literal(edition["headline"]) + "**", "heading-3"))
            if edition.get("tape"):
                focus.append(md(edition["tape"] + "\n" + edition["breadth"]))
            if edition.get("replay"):
                focus.append(md("收盘回放 · 观点为本次复核，历史样本取自公开规则榜"))
            focus.append(md(f"**今日发现**　{len(picks)} 只", "heading-3"))
            if edition.get("radar"):
                focus.append(md(literal(edition["coverage"] + " · " + edition["radar"]), "notation"))
            for pick in picks:
                name = literal(pick["name"])
                label = pick.get("reason") or labels[pick["strategy"]]
                analysis = pick["analysis"]
                focus.append(md(f"**{name}**　{price(pick.get('price'))}　"
                                f"<text_tag color='indigo'>{label}</text_tag>"))
                focus.append(md(" · ".join(literal(t) for t in (
                    pick.get("industry") or "行业待核", pick.get("business") or "主营资料待核"))))
                if analysis.get("thesis"):
                    focus.append(md(literal(analysis["thesis"][:90])))
                if analysis.get("watch"):
                    focus.append(md(literal(analysis["watch"])))
                stats = [f"{labels[pick['strategy']]}第 {pick['rank']} 名"]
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
            elements.append({"tag": "column_set", "columns": [{
                "tag": "column", "width": "weighted", "weight": 1, "background_style": "indigo-50",
                "padding": "12px", "vertical_spacing": "8px", "elements": focus,
            }]})

        elements.append(md(f"**自选跟踪**　{len(watch)} 只　<font color='grey'>点股票名看分析</font>", "heading-3"))
        if not chunk:
            elements.append(md("当前自选名单为空。"))
        for stock in chunk:
            change = stock.get("change")
            quote = price(stock.get("price"))
            if change is not None:
                quote += f"　{change:+.2f}%"
            if stock.get("thesis"):
                elements.append(md(literal(stock["thesis"][:95])))
            info = [literal(stock["code"])]
            if stock.get("valid") and stock.get("advice"):
                info.append(literal(stock["advice"]))
            if stock.get("changed"):
                info.append("上期" + literal(stock["previous"]))
            if stock.get("hits"):
                info.append("命中" + "、".join(literal(tag) for tag in stock["hits"]))
            elements.append(panel(f"**{literal(stock['name'])}**　{quote}",
                                  [" · ".join(info), *analysis_lines(stock), *source_links(stock["code"])]))

        if index == len(chunks) - 1:
            events = edition.get("events", [])
            active = edition.get("active", [])
            for offset in range(0, len(events), 12):
                batch = events[offset:offset+12]
                elements.append(panel(f"节点复盘与补录 · {len(batch)} 项",
                                      ["\n\n".join(literal(s) for s in batch)]))
            for offset in range(0, len(active), 30):
                batch = active[offset:offset+30]
                elements.append(panel(f"往期跟踪 · {len(batch)} 条",
                                      ["\n".join(literal(r["line"]) for r in batch)]))
            if edition.get("friday"):
                elements.append(panel("周五策略成绩单", ["\n".join(edition["weekly"])
                                      or "确认投递且同批结算完整的样本尚不足。"]))
            todo = [literal(s["name"] + " · " + s["watch"][:80]) for s in watch if s.get("watch")]
            if todo:
                elements.append(md("**下个交易日**\n" + "\n".join(todo[:3])))
            elements.append(md(f"[当日规则榜]({source}) · 次日开盘起算，T+1/3/5/10/20，超额对比沪深300。"
                               "纸面跟踪，不计费用。", "notation"))
        weekday = "一二三四五六日"[trade_day.weekday()]
        cards.append({"schema": "2.0", "config": {"width_mode": "default"},
                      "header": {"template": "indigo", "title": {"tag": "plain_text", "content": "A 股收盘观察"},
                                 "subtitle": {"tag": "plain_text", "content": day}},
                      "body": {"padding": "12px", "vertical_spacing": "8px", "elements": elements}})
    pages = []
    for card in cards:
        fit_card(card)
        page = deepcopy(card)
        page["body"]["elements"] = []
        for elem in card["body"]["elements"]:
            items = page["body"]["elements"]
            if items and encoded_size(page) + encoded_size(elem) > 26000:
                pages.append(page)
                page = deepcopy(card)
                page["body"]["elements"] = []
            page["body"]["elements"].append(elem)
        pages.append(page)
    for i, page in enumerate(pages, 1):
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

    for limit in (740, 440, 230):
        if encoded_size(card) <= 26000:
            return
        for group in walk(elements):
            for item in group["elements"]:
                value = item["content"]
                if value.startswith("**") and len(value) > limit:
                    item["content"] = re.sub(r"&#?\d*$", "", value[:limit]) + "…"
