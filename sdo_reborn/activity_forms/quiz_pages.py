"""Read only the pages explicitly linked by SDO for one open attempt."""

from copy import copy
import re
from urllib.parse import parse_qs, urlencode, urljoin, urlparse

from bs4 import BeautifulSoup

from ..client import SDOError, safe_url

ATTEMPT = "/mod/quiz/attempt.php"
INCOMPLETE = "СДО не предоставила все вопросы теста. Неполный тест в Gemini не отправлен."


def page_info(soup, url):
    query = parse_qs(urlparse(url).query)
    forms = [form for form in soup.select('#region-main form[action]') if form.select_one('.que')
             and urlparse(urljoin(url, form["action"])).path == "/mod/quiz/processattempt.php"]
    if len(forms) != 1:
        raise SDOError(INCOMPLETE)
    hidden = {}
    for node in forms[0].select('input[type="hidden"][name]'):
        key = node["name"]
        if key in {"attempt", "thispage", "nextpage", "slots"}:
            if key in hidden:
                raise SDOError(INCOMPLETE)
            hidden[key] = node.get("value", "")
    if hidden.get("slots") and len(hidden["slots"].split(",")) != len(forms[0].select(".que")):
        raise SDOError(INCOMPLETE)
    attempt = query.get("attempt", [hidden.get("attempt", "")])[0]
    page = query.get("page", [hidden.get("thispage", "0")])[0]
    if not attempt.isdecimal() or not page.isdecimal() or hidden.get("attempt", attempt) != attempt:
        raise SDOError(INCOMPLETE)
    if hidden.get("thispage", page) != page:
        raise SDOError(INCOMPLETE)
    links = {}
    buttons = soup.select(".qnbutton, [id^=quiznavbutton]")
    if any(b.get("id", "").startswith("quiznavbutton") for b in buttons):
        buttons = [b for b in buttons if b.get("id", "").startswith("quiznavbutton")]
    cmid = query.get("cmid")
    for button in buttons:
        if not button.get("href"):
            if "thispage" not in button.get("class", []):
                raise SDOError(INCOMPLETE)
            continue
        target = urlparse(safe_url(urljoin(url, button["href"])))
        args = parse_qs(target.query)
        number = args.get("page", ["0"])[0]
        if target.path != ATTEMPT or args.get("attempt") != [attempt] or not number.isdecimal():
            raise SDOError(INCOMPLETE)
        if "cmid" in args:
            if cmid and cmid != args["cmid"]:
                raise SDOError(INCOMPLETE)
            cmid = args["cmid"]
        params = {"attempt": attempt, "page": int(number)}
        if cmid:
            params["cmid"] = cmid[0]
        links[int(number)] = target._replace(query=urlencode(params), fragment="").geturl()
    return attempt, int(page), hidden.get("nextpage"), links, len(buttons)


def nav_map(soup, url, attempt=""):
    """Extract the full question navigation map for an open quiz attempt."""
    query = parse_qs(urlparse(url).query)
    if not attempt:
        attempt = query.get("attempt", [""])[0]
    current_raw = query.get("page", [""])[0]
    if not current_raw.isdecimal():
        page_input = soup.select_one('#region-main form input[type="hidden"][name="thispage"]')
        current_raw = page_input.get("value", "0") if page_input else "0"
    current_page = int(current_raw) if current_raw.isdecimal() else 0
    buttons = soup.select(".qnbutton, [id^=quiznavbutton]")
    if any(b.get("id", "").startswith("quiznavbutton") for b in buttons):
        buttons = [b for b in buttons if b.get("id", "").startswith("quiznavbutton")]
    cmid = query.get("cmid", [""])[0]
    items = []
    nav_pages = {}
    page_counts = {}
    current_index = 0
    for idx, button in enumerate(buttons, 1):
        clone = copy(button)
        for hidden in clone.select(".accesshide, .sr-only"):
            hidden.decompose()
        raw_label = clone.get_text(" ", strip=True)
        match = re.search(r"\d+", raw_label)
        label = match.group(0) if match else (raw_label or str(idx))
        cls = set(button.get("class", []))
        on_page = "thispage" in cls
        answered = bool(cls & {"answersaved", "complete", "correct", "partiallycorrect", "incorrect"})
        flagged = "flagged" in cls
        page_num = None
        page_index = 0
        blocked = False
        href = button.get("href")
        if href and attempt.isdecimal():
            try:
                target = urlparse(safe_url(urljoin(url, href)))
                args = parse_qs(target.query)
                number = args.get("page", ["0"])[0]
                if target.path == ATTEMPT and args.get("attempt") == [attempt] and number.isdecimal():
                    page_num = int(number)
                    page_cmid = args.get("cmid", [cmid])[0] if ("cmid" in args or cmid) else ""
                    params = {"attempt": attempt, "page": page_num}
                    if page_cmid and page_cmid.isdecimal():
                        params["cmid"] = page_cmid
                    nav_pages[page_num] = target._replace(query=urlencode(params), fragment="").geturl()
                    page_index = page_counts.get(page_num, 0)
                    page_counts[page_num] = page_index + 1
                    if page_num == current_page:
                        on_page = True
                else:
                    blocked = not on_page
            except (SDOError, ValueError):
                blocked = not on_page
        else:
            if on_page:
                page_num = current_page
                page_index = current_index
                current_index += 1
            else:
                blocked = True
        if on_page and href and page_num == current_page:
            current_index = max(current_index, page_index + 1)
        items.append({
            "label": label,
            "page": page_num,
            "pageIndex": page_index,
            "onPage": on_page,
            "answered": answered,
            "flagged": flagged,
            "blocked": blocked,
        })
    return {"currentPage": current_page, "items": items, "navPages": nav_pages}


def read_other_pages(client, info, groups, parse_forms):
    if not info:
        raise SDOError(INCOMPLETE)
    attempt, current, _, _, _ = info
    waiting = [(info, groups)]
    pages = {}
    links = {}
    expected = 0
    last = None
    while waiting or links.keys() - pages.keys():
        if waiting:
            meta, questions = waiting.pop()
        else:
            index = min(links.keys() - pages.keys())
            response = client._authenticated_response(links[index])
            if urlparse(safe_url(response.url)).path != ATTEMPT:
                raise SDOError(INCOMPLETE)
            soup = BeautifulSoup(response.text, "html.parser")
            meta = page_info(soup, response.url)
            if meta[:2] != (attempt, index):
                raise SDOError(INCOMPLETE)
            forms = [f for f in parse_forms(soup, response.url) if any(g["question"] for g in f["groups"])]
            if len(forms) != 1:
                raise SDOError(INCOMPLETE)
            questions = forms[0]["groups"]
        _, page, following, found, total = meta
        if not questions or len(pages) >= 200 or not all(g["question"] for g in questions):
            raise SDOError(INCOMPLETE)
        pages[page] = questions
        if expected and total and expected != total:
            raise SDOError(INCOMPLETE)
        for index, link in found.items():
            if index in links and links[index] != link:
                raise SDOError(INCOMPLETE)
            links[index] = link
        expected = max(expected, total)
        if following == "-1":
            if last is not None and last != page:
                raise SDOError(INCOMPLETE)
            last = page
        elif following is not None and (not following.isdecimal() or int(following) not in links):
            raise SDOError(INCOMPLETE)
    count = sum(map(len, pages.values()))
    if (set(pages) != set(range(len(pages))) or (expected and count != expected)
            or (last is None and not expected) or (last is not None and last != len(pages) - 1)):
        raise SDOError(INCOMPLETE)
    return [group for page in sorted(pages) if page != current for group in pages[page]]
