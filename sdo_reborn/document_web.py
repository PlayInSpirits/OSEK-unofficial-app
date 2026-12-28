"""Find exact and similar matches in public search results for a sample of a document."""

import ipaddress
import re
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from urllib.parse import quote, urlsplit

import requests
from bs4 import BeautifulSoup

from .document_check import WORDS, DocumentError

GROUPS = {
    "general": ("plumb", "wiki", "cyberleninka"),
    "academic": ("cyberleninka", "openalex", "doaj", "wiki"),
}
USER_AGENT = "OSEK-Remastered (https://github.com/PlayInSpirits/OSEK-unofficial-app)"
MAX_SAMPLES = 20
SAMPLE_WORDS = 8
MAX_CONSECUTIVE_ERRORS = 3

STOP_WORDS = {
    "и", "в", "во", "не", "что", "он", "на", "я", "с", "со", "как", "а", "то",
    "все", "она", "так", "его", "но", "да", "ты", "к", "у", "же", "вы", "за",
    "бы", "по", "только", "ее", "её", "мне", "было", "вот", "от", "меня", "еще",
    "ещё", "нет", "о", "из", "ему", "теперь", "когда", "даже", "ну", "вдруг",
    "ли", "если", "уже", "или", "ни", "быть", "был", "него", "до", "вас",
    "нибудь", "опять", "уж", "вам", "ведь", "там", "потом", "себя", "ничего",
    "ей", "может", "они", "тут", "где", "есть", "надо", "ней", "для", "мы",
    "тебя", "их", "чем", "была", "сам", "чтоб", "без", "будто", "чего", "раз",
    "тоже", "себе", "под", "будет", "ж", "тогда", "кто", "этот", "того",
    "потому", "этого", "какой", "совсем", "ним", "здесь", "этом", "один",
    "почти", "мой", "тем", "чтобы", "нее", "неё", "при", "эта", "эти", "эту",
    "это", "the", "and", "for", "with", "that", "this", "from", "are", "was",
    "were", "have", "has", "had", "not", "but", "you", "all", "can", "into",
}
HEADER_SKIP_RE = re.compile(
    r"^\s*(?:студент|группа|специальность|профиль|направление|дисциплина|вариант|"
    r"выполнил[а]?|проверил[а]?|преподаватель|руководитель|колледж|ф\.?\s*и\.?\s*о\.?)\b",
    re.IGNORECASE,
)
REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s*)?(?:список\s+(?:использованн\w+\s+)?(?:источников|литературы)|"
    r"библиографическ\w+\s+список|источники|литература)\s*:?\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Sample:
    part: int
    text: str
    words: tuple[str, ...]
    content_words: frozenset[str]


def _content_terms(words):
    return frozenset(w for w in words if len(w) > 2 and w not in STOP_WORDS and any(ch.isalpha() for ch in w))


def _valid_window(terms):
    if len(terms) < SAMPLE_WORDS:
        return False
    alpha_count = sum(1 for term in terms if any(ch.isalpha() for ch in term))
    return alpha_count >= max(5, int(len(terms) * 0.6))


def _make_sample(part, display, terms):
    return Sample(part, display, terms, _content_terms(terms))


def _plain_text(value):
    if not isinstance(value, str) or not value:
        return ""
    return BeautifulSoup(value, "html.parser").get_text(" ") if "<" in value else value


def _reconstruct_abstract(inverted):
    if not isinstance(inverted, dict) or not inverted:
        return ""
    positioned = {}
    for word, positions in inverted.items():
        if not isinstance(word, str) or not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and 0 <= pos < 2000:
                positioned[pos] = word
    return " ".join(positioned[i] for i in sorted(positioned))


def samples_for(document):
    candidates = []
    in_references = False
    for index, part in enumerate(document.parts, 1):
        for line in part.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            if len(stripped) <= 80 and REFERENCES_HEADING_RE.match(stripped):
                in_references = True
                continue
            if in_references:
                continue
            if len(stripped) <= 140 and HEADER_SKIP_RE.match(stripped):
                continue
            if any(marker in line for marker in ('@', '://', '\\')):
                continue
            words = [(m.group(), m.start(), m.end()) for m in WORDS.finditer(line)]
            for pos in range(0, len(words) - SAMPLE_WORDS + 1, SAMPLE_WORDS):
                window = words[pos:pos + SAMPLE_WORDS]
                terms = tuple(word.casefold() for word, _, _ in window)
                if not _valid_window(terms):
                    continue
                display = line[window[0][1]:window[-1][2]]
                if len(display) <= 220:
                    candidates.append(_make_sample(index, display, terms))
    # PDF and narrow documents may wrap lines before a complete phrase.
    if not candidates:
        for index, part in enumerate(document.parts, 1):
            lines = [
                line for line in part.splitlines()
                if not any(ch in line for ch in ('@', '://', '\\'))
                and not (len(line.strip()) <= 80 and REFERENCES_HEADING_RE.match(line))
            ]
            terms = tuple(word.casefold() for word in WORDS.findall(' '.join(lines)))
            for pos in range(0, len(terms) - SAMPLE_WORDS + 1, SAMPLE_WORDS):
                window = terms[pos:pos + SAMPLE_WORDS]
                if _valid_window(window) and len(' '.join(window)) <= 220:
                    candidates.append(_make_sample(index, ' '.join(window), window))
    unique = list({sample.words: sample for sample in reversed(candidates)}.values())[::-1]
    if len(unique) <= MAX_SAMPLES:
        return unique
    return [unique[round(i * (len(unique) - 1) / (MAX_SAMPLES - 1))] for i in range(MAX_SAMPLES)]


def _match_score(sample, plain_text):
    normalized_words = WORDS.findall(plain_text.casefold())
    if not normalized_words:
        return None, 0
    phrase = ' ' + ' '.join(sample.words) + ' '
    haystack = ' ' + ' '.join(normalized_words) + ' '
    if phrase in haystack:
        return 'exact', 100
    target = sample.content_words
    if len(target) < 4:
        return None, 0
    source_terms = set(normalized_words)
    overlap = len(target & source_terms)
    ratio = overlap / len(target)
    if overlap >= 5 or (overlap >= 4 and ratio >= 0.7):
        return 'similar', round(ratio * 100)
    return None, 0


def public_url(value):
    if not isinstance(value, str):
        return None
    if any(ord(ch) < 33 or ch.isspace() for ch in value) or '\\' in value:
        return None
    try:
        parsed = urlsplit(value)
        host = parsed.hostname or ''
        if (parsed.scheme not in {'http', 'https'} or parsed.username is not None or parsed.password is not None
                or '.' not in host or host.endswith(('.localhost', '.local', '.internal')) or parsed.port is not None):
            return None
        try:
            if not ipaddress.ip_address(host).is_global:
                return None
        except ValueError:
            if not host.rsplit('.', 1)[-1].isalpha():
                return None
    except ValueError:
        return None
    return value


def open_check_link(url):
    url = public_url(url)
    return bool(url and webbrowser.open(url))


def get_json(session, url, **params):
    response = session.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=(4, 6), allow_redirects=False)
    if response.status_code != 200:
        raise requests.HTTPError(response=response)
    body = response.json()
    if not isinstance(body, dict) or 'error' in body:
        raise ValueError('Unexpected response from search index')
    return body


def search_plumb(session, phrase):
    body = get_json(session, 'https://plumbsearch.org/search', q=phrase, format='json')
    return [(row.get('url'), row.get('title'), row.get('content')) for row in body.get('results', [])[:5]]


def search_wiki(session, phrase):
    language = 'ru' if any('а' <= letter <= 'я' or letter == 'ё' for letter in phrase) else 'en'
    body = get_json(session, f'https://{language}.wikipedia.org/w/api.php', action='query', generator='search',
                    gsrsearch=f'"{phrase}"', gsrnamespace=0, gsrlimit=2, prop='extracts|info',
                    explaintext=1, exlimit=2, inprop='url', format='json', formatversion=2)
    return [(row.get('fullurl'), row.get('title'), row.get('extract'))
            for row in body.get('query', {}).get('pages', [])]


def search_doaj(session, phrase):
    expression = quote(f'bibjson.abstract:"{phrase}"', safe='')
    body = get_json(session, f'https://doaj.org/api/v4/search/articles/{expression}', pageSize=5)
    return [(f"https://doaj.org/article/{row['id']}", row['bibjson'].get('title'), row['bibjson'].get('abstract'))
            for row in body.get('results', []) if 'id' in row and 'bibjson' in row]


def search_openalex(session, phrase):
    body = get_json(
        session,
        'https://api.openalex.org/works',
        search=phrase,
        **{'per-page': 5, 'select': 'id,doi,title,abstract_inverted_index'},
    )
    out = []
    for row in body.get('results', []):
        url = row.get('doi') or row.get('id')
        abstract = _reconstruct_abstract(row.get('abstract_inverted_index'))
        if url and (abstract or row.get('title')):
            out.append((url, row.get('title'), abstract or row.get('title')))
    return out


def search_cyberleninka(session, phrase):
    response = session.post(
        'https://cyberleninka.ru/api/search',
        json={'mode': 'articles', 'q': phrase, 'size': 5, 'from': 0},
        headers={'User-Agent': USER_AGENT, 'Content-Type': 'application/json'},
        timeout=(4, 6),
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise requests.HTTPError(response=response)
    body = response.json()
    if not isinstance(body, dict):
        raise ValueError('Unexpected response from CyberLeninka')
    out = []
    for row in body.get('articles', []):
        link = row.get('link')
        if not isinstance(link, str) or not link.startswith('/article/'):
            continue
        title = _plain_text(row.get('name'))
        annotation = _plain_text(row.get('annotation'))
        out.append(('https://cyberleninka.ru' + link, title, annotation or title))
    return out


SEARCHERS = {
    'plumb': search_plumb,
    'wiki': search_wiki,
    'doaj': search_doaj,
    'openalex': search_openalex,
    'cyberleninka': search_cyberleninka,
}


def check_online(document, group, progress, cancelled=lambda: False):
    samples = samples_for(document)
    if not samples:
        raise DocumentError('Для поиска нужна хотя бы одна фраза из восьми слов.')
    providers = GROUPS[group]
    total = len(samples) * len(providers)
    completed = 0
    lock = Lock()
    progress(0, total)

    def mark(count):
        nonlocal completed
        with lock:
            completed += count
            progress(completed, total)

    def run(provider):
        matches = []
        checked = 0
        consecutive_errors = 0
        last_error = ''
        with requests.Session() as session:
            for index, sample in enumerate(samples):
                if cancelled():
                    break
                try:
                    candidates = SEARCHERS[provider](session, ' '.join(sample.words))
                    consecutive_errors = 0
                except (requests.RequestException, ValueError, TypeError, KeyError) as exc:
                    status = getattr(getattr(exc, 'response', None), 'status_code', None)
                    last_error = 'Достигнут лимит запросов' if status == 429 else 'Источник не ответил или вернул ошибку'
                    consecutive_errors += 1
                    mark(1)
                    if status == 429 or consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                        mark(len(samples) - index - 1)
                        break
                    continue
                checked += 1
                sources = []
                best_kind = None
                best_score = 0
                for url, title, content in candidates:
                    url = public_url(url)
                    if not url or not isinstance(content, str) or not content:
                        continue
                    plain = _plain_text(content)
                    kind, score = _match_score(sample, plain)
                    if not kind or any(s['url'] == url for s in sources):
                        continue
                    sources.append({
                        'url': url,
                        'title': (_plain_text(title) or url)[:200],
                        'kind': kind,
                        'score': score,
                    })
                    if kind == 'exact' or (best_kind != 'exact' and score > best_score):
                        best_kind = kind
                        best_score = score
                if sources:
                    sources.sort(key=lambda s: (0 if s['kind'] == 'exact' else 1, -s['score']))
                    matches.append({
                        'text': sample.text,
                        'page': sample.part if document.paginated else None,
                        'kind': best_kind or 'exact',
                        'score': best_score,
                        'sources': sources,
                    })
                mark(1)
        if checked == 0 and last_error:
            error = last_error
        elif last_error and consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
            error = last_error
        else:
            error = ''
        return {'id': provider, 'checked': checked, 'sampled': len(samples), 'matches': matches, 'error': error}

    with ThreadPoolExecutor(max_workers=len(providers)) as pool:
        return list(pool.map(run, providers))
