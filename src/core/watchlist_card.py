"""Render the watchlist/discovery edition for Feishu group chats."""

from datetime import date
import re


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
    sections = [("模型判断", row.get("thesis"))]
    sections.extend((item["label"], item["text"]) for item in row.get("details", []))
    sections.extend([("主要风险", row.get("risk")), ("下个交易日", row.get("watch"))])
    lines = [f"**{literal(label)}**\n{literal(value)}" for label, value in sections if value]
    for filing in row.get("filings", []):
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


def build_cards(day, watch, picks, notes, tracking, labels, source):
    """Keep issues with long watchlists inside Feishu's per-card size limits."""
    trade_day = date.fromisoformat(day)
    chunks = [watch[i:i + 3] for i in range(0, len(watch), 3)] or [[]]
    cards = []
    for index, chunk in enumerate(chunks):
        elements = []
        if index == 0:
            focus = [md("**今日发现**", "heading-3")]
            for pick in picks:
                name = literal(pick["name"])
                label = labels[pick["strategy"]]
                analysis = pick["analysis"]
                focus.append(md(f"**{name}**　{price(pick.get('price'))}　"
                                f"<text_tag color='indigo'>{label}</text_tag>"))
                focus.append(md(" · ".join(literal(t) for t in (
                    pick.get("industry") or "行业待核", pick.get("business") or "主营资料待核"))))
                if analysis.get("watch"):
                    focus.append(md(literal(analysis["watch"])))
                stats = [f"{label}第 {pick['rank']} 名"]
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
            settled = []
            for result in tracking:
                if result["due"] == day:
                    outcome = result.get("outcome")
                    value = (f"{outcome['return_pct']:+.2f}% · 相对沪深 300 "
                             f"{outcome['excess_return_pct']:+.2f} 个百分点" if outcome else "结算数据待补")
                    settled.append(f"**{literal(result['name'])}**　{value}")
            if settled:
                elements.append(panel("今日到期 · 五日跟踪", settled))
            elements.append(md(f"[当日规则榜]({source})　·　候选按次日开盘至第 5 个交易日收盘跟踪", "notation"))
        page = f"　{index + 1}/{len(chunks)}" if len(chunks) > 1 else ""
        weekday = "一二三四五六日"[trade_day.weekday()]
        cards.append({"schema": "2.0", "config": {"width_mode": "default"},
                      "header": {"template": "indigo", "title": {"tag": "plain_text", "content": "A 股收盘观察"},
                                 "subtitle": {"tag": "plain_text", "content": f"{day}　周{weekday}{page}"}},
                      "body": {"padding": "12px", "vertical_spacing": "8px", "elements": elements}})
    return cards
