"""Study forms backed by the current Moodle session."""

import json
import re
from copy import copy
from pathlib import Path
from urllib.parse import parse_qs, unquote, urljoin, urlparse
from uuid import uuid4

import pypdfium2
from bs4 import BeautifulSoup
from requests_toolbelt.multipart.encoder import MultipartEncoder

from ..client import SDOError, SDONotFound, safe_url
from ..diagnostic_log import logger
from .quiz_pages import ATTEMPT, nav_map, page_info

UPLOAD_MODULES = {"assign", "assignauto", "assignpractice"}
FORM_TARGETS = {f"/mod/{module}/view.php" for module in UPLOAD_MODULES}
FORM_TARGETS.update({"/mod/quiz/startattempt.php", "/mod/quiz/processattempt.php"})
SUPPORTED_QUESTIONS = {"multichoice", "truefalse", "shortanswer", "numerical", "match", "essay", "description", "gapselect", "multianswer", "ddwtos"}


def _ddwtos_class_num(classes, prefix):
    for cls in classes or ():
        match = re.fullmatch(rf"{prefix}(\d+)", cls)
        if match:
            return int(match.group(1))
    return None


def _extract_ddwtos_widgets(area, allowed):
    groups = {}
    for node in area.select(".answercontainer .draghome"):
        classes = node.get("class", [])
        if "dragplaceholder" in classes:
            continue
        choice = _ddwtos_class_num(classes, "choice")
        if choice is None:
            continue
        group = _ddwtos_class_num(classes, "group") or 1
        text = " ".join(node.get_text(" ", strip=True).replace("\xa0", " ").split())
        if text:
            groups.setdefault(group, {}).setdefault(choice, text)
    if not groups:
        return []
    places = list(enumerate(area.select("input.placeinput[name]")))
    places.sort(key=lambda item: (
        _ddwtos_class_num(item[1].get("class", []), "place") or 999999,
        item[0],
    ))
    widgets = []
    for _, node in places:
        if node.has_attr("disabled"):
            continue
        classes = node.get("class", [])
        group = _ddwtos_class_num(classes, "group") or 1
        group_choices = groups.get(group)
        if not group_choices:
            continue
        place_num = _ddwtos_class_num(classes, "place") or (len(widgets) + 1)
        options = [{"value": "0", "label": ""}] + [
            {"value": str(choice), "label": label}
            for choice, label in sorted(group_choices.items())
        ]
        valid_values = {opt["value"] for opt in options}
        raw_value = node.get("value", "0")
        value = raw_value if raw_value in valid_values else "0"
        name = node["name"]
        widgets.append({
            "name": name,
            "kind": "select",
            "label": f"Пропуск {place_num}",
            "value": value,
            "checked": False,
            "options": options,
            "caption": [],
            "number": "",
        })
        allowed.setdefault(name, set()).update(valid_values)
    return widgets


def upload_extensions(form, upload):
    descriptions = form.select(".form-filetypes-descriptions")
    if not descriptions:
        hint = form.find(string=re.compile(r"Разреш[её]нные типы файлов", re.I))
        listing = hint.find_next("ul") if hint else None
        if listing and form in listing.parents:
            descriptions = listing.select("li")
    values = {ext.lower() for item in descriptions for ext in
              re.findall(r"(?<![\w.*])\.[a-zA-Z0-9]+\b", item.get_text(" ", strip=True))}
    if values:
        return sorted(values)
    for source in (upload, upload.get("filepicker"), upload.get("fpoptions")):
        if not isinstance(source, dict) or not source.get("accepted_types"):
            continue
        types = source["accepted_types"]
        types = types if isinstance(types, list) else [types]
        if all(re.fullmatch(r"\.[a-zA-Z0-9]+", str(value)) for value in types):
            return sorted({value.lower() for value in types})
        return []
    return []


def answer_label(node, form):
    # Moodle may put the caption in a sibling and link it through ARIA
    # instead of emitting a <label for="...">.
    def meaningful(tag):
        return tag and (tag.get_text(" ", strip=True) or tag.select_one("img"))

    label = form.find("label", attrs={"for": node["id"]}) if node.get("id") else None
    if not meaningful(label) and not node.get("id"):
        label = node.find_parent("label")
    if not meaningful(label):
        ids = node.get("aria-labelledby", "").split()
        references = [form.find(id=target) for target in ids]
        references = [tag for tag in references if meaningful(tag)]
        if references:
            return " ".join(tag.get_text(" ", strip=True) for tag in references).strip(), references
        label = node.find_parent("label")
    if not meaningful(label) and node.get("type") in {"radio", "checkbox"}:
        row = node.find_parent(class_=lambda value: value and re.fullmatch(r"r\d+", value))
        if row:
            label = row.select_one(".flex-fill, [data-region='answer-text'], .answertext")
    if meaningful(label):
        return label.get_text(" ", strip=True), [label]
    return node.get("aria-label") or node.get("placeholder") or "Ответ", []


def answer_caption(labels, row, project, url):
    captions = [copy(tag) for tag in labels]
    marker = row.select_one(".answernumber") if row else None
    number = marker.get_text(" ", strip=True) if marker else ""
    for caption in captions:
        for duplicate in caption.select(".answernumber"):
            if not number:
                number = duplicate.get_text(" ", strip=True)
            duplicate.decompose()
    return number, [project(tag, url) for tag in captions]


class QuizFinishNotFound(SDOError):
    """POST was already issued; only reconcile by reading this student's exact attempt."""

    def __init__(self, source, attempt, module, response=None):
        super().__init__("СДО не подтвердила состояние попытки. Повторно ничего не отправлено.")
        self.source, self.attempt, self.module, self.response = source, attempt, module, response


class ActivityForms:
    def __init__(self, client):
        self.client = client
        self.pending = {}
        self._attempts = {}
        self._quiz_modules = {}
        self._quiz_nav = {}

    def attempt(self, token):
        if token not in self._attempts:
            raise SDOError("Откройте актуальную попытку теста.")
        return self._attempts[token]

    def describe(self, soup, url, project):
        module = urlparse(url).path.split("/")[2]
        if module not in UPLOAD_MODULES | {"quiz"}:
            return []
        main = soup.select_one("#region-main")
        if not main:
            return []
        managers = {}
        for script in soup.find_all("script"):
            source = script.get_text()
            for match in re.finditer(r"M\.form_filemanager\.init\(Y,\s*(\{)", source):
                try:
                    state = json.JSONDecoder().raw_decode(source[match.start(1):])[0]
                except ValueError:
                    continue
                managers[str(state.get("itemid", ""))] = state
        rendered = []
        for form in main.select("form[action]"):
            action = urljoin(url, form["action"])
            path = urlparse(action).path
            if path not in FORM_TARGETS or form.get("method", "").lower() != "post":
                continue
            try:
                action = safe_url(action)
            except SDOError:
                continue
            if path == "/mod/quiz/startattempt.php" and main.select_one("form input[name='_qf__mod_quiz_preflight_check_form']") and not form.select_one("input[name='_qf__mod_quiz_preflight_check_form']"):
                continue
            buttons = []
            for node in form.select("button, input[type='submit']"):
                if node.has_attr("disabled") or node.get("type", "submit") != "submit":
                    continue
                label = node.get_text(" ", strip=True) if node.name == "button" else node.get("value", "")
                if label and node.get("name") not in {"cancel", "resetbutton"}:
                    buttons.append((label, node.get("name"), node.get("value", label)))
            if not buttons:
                continue
            hidden = {x["name"]: x.get("value", "") for x in form.select('input[type="hidden"][name]:not([disabled])')}
            if not hidden.get("sesskey"):
                continue
            if path == "/mod/quiz/processattempt.php":
                attachments = form.select('.que.essay input[type="hidden"][name$="_attachments"]')
                if len(attachments) > 1 or len(form.select(".filemanager")) > 1:
                    continue
                upload = managers.get(attachments[0].get("value")) if attachments else None
                if attachments and not upload:
                    continue
            else:
                upload = next((managers[value] for field, value in hidden.items()
                               if value in managers and ("files" in field or "filemanager" in field)), None)
            if form.select_one(".filemanager") and not upload:
                continue
            questions = form.select(".que")
            unsupported = [q.get("class", []) for q in questions if not SUPPORTED_QUESTIONS.intersection(q.get("class", []))]
            if unsupported:
                logger.warning("unsupported_quiz_question types=%s", unsupported[:5])
                continue
            groups = []
            allowed = {}
            for area in questions or [form]:
                widgets = []
                gap_index = 0
                area_classes = set(area.get("class", []))
                is_ddwtos = "ddwtos" in area_classes
                is_gap = bool({"gapselect", "multianswer"}.intersection(area_classes))
                if is_ddwtos:
                    widgets.extend(_extract_ddwtos_widgets(area, allowed))
                for node in area.select("input[name],textarea[name],select[name]"):
                    kind = node.get("type", "text") if node.name == "input" else node.name
                    if node.has_attr("disabled") or kind not in {"text", "password", "number", "checkbox", "radio", "textarea", "select"}:
                        continue
                    name = node["name"]
                    label, labels = answer_label(node, form)
                    if re.search(r"\{\s*\$[a-zа-яё0-9_]+\s*\}|\$a\b", label, re.IGNORECASE) or (
                        is_gap and (label == "Ответ" or re.fullmatch(r"(?:blank|пропуск)\s*\d+(?:\s+(?:вопрос|question)\s*\d+)?", label, re.IGNORECASE))
                    ):
                        gap_index += 1
                        label = f"Пропуск {gap_index}"
                    options = [{"value": opt.get("value", ""), "label": opt.get_text(" ", strip=True)} for opt in node.select("option:not([disabled])")]
                    value = node.get_text() if kind == "textarea" else node.get("value", "1" if kind in {"checkbox", "radio"} else "")
                    if kind == "select":
                        selected = node.select_one("option[selected]") or node.select_one("option")
                        value = selected.get("value", "") if selected else ""
                    number, caption = ("", [])
                    if kind in {"radio", "checkbox"}:
                        row = node.find_parent(class_=lambda value: value and re.fullmatch(r"r\d+", value))
                        number, caption = answer_caption(labels, row, project, url)
                    widgets.append({
                        "name": name, "kind": kind, "label": label, "value": value,
                        "checked": node.has_attr("checked"), "options": options,
                        "caption": caption, "number": number,
                    })
                    if kind == "select":
                        allowed.setdefault(name, set()).update(option["value"] for option in options)
                    elif kind in {"radio", "checkbox"}:
                        allowed.setdefault(name, set()).add(value)
                    else:
                        allowed[name] = None
                question = area.select_one(".qtext") if questions else None
                if questions and is_ddwtos and question is not None:
                    qclone = BeautifulSoup(str(question), "html.parser").select_one(".qtext")
                    if qclone is not None:
                        for hidden_node in qclone.select(".accesshide, .sr-only"):
                            hidden_node.decompose()
                        for drop_idx, drop in enumerate(qclone.select(".drop"), 1):
                            place_num = _ddwtos_class_num(drop.get("class", []), "place") or drop_idx
                            parent_p = drop.parent if drop.parent and drop.parent.name in {"p", "div", "li"} else None
                            surrounding = ""
                            if parent_p is not None:
                                other = " ".join(
                                    t.strip() for t in parent_p.find_all(string=True)
                                    if t.parent is not drop and drop not in t.parents
                                ).replace("\xa0", " ").strip()
                                surrounding = other
                            if parent_p is not None and not surrounding and not parent_p.select("img"):
                                drop.replace_with("")
                                if not parent_p.select(".drop, img") and not parent_p.get_text(" ", strip=True).replace("\xa0", "").strip():
                                    parent_p.decompose()
                            else:
                                drop.replace_with(f" ___ ({place_num}) ")
                        question = qclone
                if questions and question is None:
                    formulation = area.select_one(".formulation")
                    if formulation is not None:
                        clone = BeautifulSoup(str(formulation), "html.parser").select_one(".formulation")
                        if clone is not None:
                            for hidden_node in clone.select(".accesshide, .sr-only, .clearer"):
                                hidden_node.decompose()
                            marker_index = 0
                            for control in clone.select("input[name],textarea[name],select[name]"):
                                ckind = control.get("type", "text") if control.name == "input" else control.name
                                if ckind == "hidden":
                                    control.decompose()
                                    continue
                                if ckind not in {"text", "password", "number", "checkbox", "radio", "textarea", "select"}:
                                    continue
                                marker_index += 1
                                block = control.find_parent(["p", "div"])
                                block_text = ""
                                if block is not None and block is not clone:
                                    block_text = " ".join(
                                        t.strip() for t in block.find_all(string=True)
                                        if t.parent is not control and control not in t.parents
                                    ).replace("\xa0", " ").strip()
                                if block is not None and block is not clone and not block.select("img, table") and re.fullmatch(r"(?:ответ|answer)?[:\s]*", block_text, re.IGNORECASE):
                                    control.decompose()
                                    if not block.select("input, select, textarea, img, table"):
                                        block.decompose()
                                else:
                                    control.replace_with(f" ___ ({marker_index}) ")
                            question = clone
                groups.append({"content": project(question, url) if question else "", "widgets": widgets, "question": bool(questions)})
            token = uuid4().hex
            self.pending[token] = (url, action, hidden, upload, allowed, buttons)
            if path == "/mod/quiz/processattempt.php":
                cmid = parse_qs(urlparse(url).query).get("cmid", [""])[0]
                if not cmid.isdecimal():
                    for anchor in soup.select(".breadcrumb a[href], #page-navbar a[href]"):
                        try:
                            target = urlparse(safe_url(urljoin(url, anchor["href"])))
                        except (ValueError, SDOError):
                            continue
                        if target.path == "/mod/quiz/view.php":
                            cmid = parse_qs(target.query).get("id", [""])[0]
                            if cmid.isdecimal():
                                break
                if cmid.isdecimal():
                    self._quiz_modules[token] = cmid
            quiz_nav_public = None
            if questions and urlparse(url).path == ATTEMPT:
                try:
                    info = page_info(soup, url)
                except SDOError:
                    info = None
                self._attempts[token] = (info, groups)
                nav = nav_map(soup, url, hidden.get("attempt") or parse_qs(urlparse(url).query).get("attempt", [""])[0])
                if nav["items"]:
                    self._quiz_nav[token] = nav["navPages"]
                    quiz_nav_public = {"currentPage": nav["currentPage"], "items": nav["items"]}
            while len(self.pending) > 35:
                oldest = next(iter(self.pending))
                del self.pending[oldest]
                self._attempts.pop(oldest, None)
                self._quiz_modules.pop(oldest, None)
                self._quiz_nav.pop(oldest, None)
            selected_files = []
            if upload:
                listing = upload.get("list")
                if isinstance(listing, list):
                    selected_files = [str(row.get("filename")) for row in listing if isinstance(row, dict) and row.get("filename") not in {None, "."}]
            allowed_extensions = upload_extensions(form, upload) if upload else []
            if upload:
                upload["_extensions"] = allowed_extensions
            assign_confirm = (
                path in {f"/mod/{m}/view.php" for m in UPLOAD_MODULES}
                and (
                    hidden.get("action") in {"submit", "submitforgrading", "confirmsubmit"}
                    or (
                        not upload
                        and not any(w["kind"] in {"text", "textarea"} for g in groups for w in g["widgets"])
                        and any(re.search(r"отправить на проверку|подтвердить|продолжить|submit assignment|continue", b[0], re.I) for b in buttons)
                    )
                )
            )
            rendered.append({
                "token": token, "groups": groups, "buttons": [item[0] for item in buttons],
                "confirm": bool(hidden.get("finishattempt") == "1" or path.endswith("startattempt.php") or assign_confirm),
                "upload": bool(upload), "maxFiles": int(upload.get("maxfiles", 0)) if upload else 0,
                "allowedExtensions": allowed_extensions,
                "maxBytes": int(upload.get("maxbytes") or 0) if upload else 0,
                "existingFiles": selected_files, "existingCount": int(upload.get("filecount", 0)) if upload else 0,
                **({"quizNav": quiz_nav_public} if quiz_nav_public else {}),
            })
        return rendered

    def set_upload_rules(self, form, rules):
        upload = self.pending[form["token"]][3]
        form["uploadRules"] = rules
        if not form["allowedExtensions"]:
            formats = re.search(r"в формате\s*:\s*((?:\.[a-z0-9]+[\s/,;]*)+)", rules, re.I)
            if formats:
                extensions = re.findall(r"\.[a-z0-9]+", formats[1].lower())
                form["allowedExtensions"] = upload["_extensions"] = extensions
        limit = re.search(r"pdf[^.\n]{0,100}?не более\s+(\d+)\s+страниц", rules, re.I)
        if limit:
            upload["_pages"] = int(limit[1])

    def validate_files(self, token, paths):
        self.upload_limit(token)
        upload = self.pending[token][3]
        extensions = upload.get("_extensions", [])
        limit = upload.get("_pages")
        for path in map(Path, paths):
            suffix = path.suffix.lower()
            if extensions and suffix not in extensions:
                raise SDOError("СДО принимает только " + ", ".join(extensions))
            if limit and suffix == ".pdf":
                try:
                    with pypdfium2.PdfDocument(path) as pdf:
                        pages = len(pdf)
                except (OSError, ValueError, pypdfium2.PdfiumError):
                    raise SDOError("Не удалось проверить страницы PDF. Проверьте файл.") from None
                if pages > limit:
                    hint = " Упакуйте PDF в ZIP." if ".zip" in extensions else ""
                    raise SDOError(f"В PDF {pages} стр., разрешено до {limit}." + hint)

    def upload_limit(self, token):
        entry = self.pending.get(token)
        upload = entry[3] if entry else None
        if not upload:
            raise SDOError("Форма загрузки больше недоступна. Откройте задание снова.")
        maximum = int(upload.get("maxfiles", 0))
        count = int(upload.get("filecount", 0))
        return maximum - count if maximum > 0 else None

    def _delete_draft_file(self, filename, filepath, settings, sesskey):
        payload = {
            "sesskey": sesskey,
            "client_id": str(settings["client_id"]),
            "itemid": str(settings["itemid"]),
            "filename": filename,
            "filepath": filepath or "/",
        }
        response = self.client._request("POST", "/repository/draftfiles_ajax.php?action=delete", data=payload)
        try:
            data = response.json()
        except ValueError:
            raise SDOError("СДО не подтвердила удаление файла.") from None
        if not isinstance(data, dict) or data.get("error"):
            raise SDOError("СДО не разрешила удалить вложение.")

    def delete_existing_file(self, token, filename):
        entry = self.pending.get(token)
        if not entry or not entry[3]:
            raise SDOError("Форма загрузки больше недоступна. Откройте задание снова.")
        _, _, hidden, upload, _, _ = entry
        if not isinstance(filename, str) or not filename:
            raise SDOError("Не указан файл для удаления.")
        listing = upload.get("list")
        if not isinstance(listing, list):
            raise SDOError("Список вложений недоступен. Удалите файл в СДО.")
        match = next((row for row in listing if isinstance(row, dict) and str(row.get("filename")) == filename), None)
        if not match:
            raise SDOError("Файл не найден в списке вложений этой формы.")
        self._delete_draft_file(filename, str(match.get("filepath") or "/"), upload, hidden["sesskey"])
        listing.remove(match)
        upload["filecount"] = max(0, int(upload.get("filecount", 0)) - 1)
        remaining = [str(row.get("filename")) for row in listing if isinstance(row, dict) and row.get("filename") not in {None, "."}]
        return {"existingFiles": remaining, "existingCount": upload["filecount"]}

    def _upload(self, path, settings, sesskey, *, _retried=False):
        picker = settings.get("filepicker") or {}
        repository = next((row for row in picker.get("repositories", {}).values() if row.get("type") == "upload"), None)
        if not repository:
            raise SDOError("СДО не разрешает загрузку файла с компьютера")
        max_bytes = int(settings.get("maxbytes", 0))
        if not path.is_file() or max_bytes > 0 and path.stat().st_size > max_bytes:
            raise SDOError("Файл недоступен или превышает лимит СДО")
        if not path.stat().st_size:
            raise SDOError("Выбранный файл пуст")
        types = settings.get("accepted_types", [])
        accepted = types if isinstance(types, list) else [types]
        fields = [
            ("repo_id", str(repository["id"])), ("env", "filemanager"),
            ("savepath", "/"), ("sesskey", sesskey),
            ("client_id", str(settings["client_id"])), ("itemid", str(settings["itemid"])),
            ("ctx_id", str(settings["context"]["id"])), ("maxbytes", str(max_bytes)),
            ("areamaxbytes", str(settings.get("areamaxbytes") or -1)),
            ("title", ""), ("author", str(picker.get("author") or settings.get("author") or "")),
            ("license", str(picker.get("defaultlicense") or settings.get("defaultlicense") or "")),
        ]
        fields.extend(("accepted_types[]", str(kind)) for kind in accepted)
        with path.open("rb") as stream:
            payload = MultipartEncoder(fields=fields + [("repo_upload_file", (path.name, stream, "application/octet-stream"))])
            response = self.client._request("POST", "/repository/repository_ajax.php?action=upload", data=payload, headers={"Content-Type": payload.content_type})
        try:
            data = response.json()
        except ValueError:
            raise SDOError("СДО не подтвердила загрузку файла") from None
        if isinstance(data, dict) and data.get("event") == "fileexists":
            if _retried:
                raise SDOError("Файл с таким именем уже загружен в СДО. Удалите старый файл или переименуйте новый.")
            try:
                self._delete_draft_file(path.name, "/", settings, sesskey)
            except SDOError:
                raise SDOError("Файл с таким именем уже загружен в СДО. Удалите старый файл или переименуйте новый.") from None
            listing = settings.get("list")
            if isinstance(listing, list):
                kept = [row for row in listing if not (isinstance(row, dict) and str(row.get("filename")) == path.name)]
                if len(kept) != len(listing):
                    settings["filecount"] = max(0, int(settings.get("filecount", 0)) - (len(listing) - len(kept)))
                    settings["list"] = kept
            return self._upload(path, settings, sesskey, _retried=True)
        if not isinstance(data, dict) or data.get("error") or not data.get("file"):
            raise SDOError("СДО отклонила файл. Проверьте формат, лимит и имя файла.")

    @staticmethod
    def _collect_file_signals(soup_node):
        evidence = soup_node.select_one("#region-main")
        signals = [evidence.get_text(" ", strip=True)] if evidence else []
        if evidence:
            signals.extend(unquote(anchor.get("href", "")) for anchor in evidence.select("a[href]"))
        for script in soup_node.select("script"):
            source = script.get_text()
            for match in re.finditer(r"M\.form_filemanager\.init\(Y,\s*(\{)", source):
                try:
                    state = json.JSONDecoder().raw_decode(source[match.start(1):])[0]
                except ValueError:
                    continue
                signals.append(json.dumps(state.get("list", []), ensure_ascii=False))
        return signals

    def submit(self, token, button, values, paths):
        logger.info("activity_submit_start attachments=%d", len(paths or ()))
        entry = self.pending.get(token)
        if not entry:
            raise SDOError("Форма устарела. Откройте её заново.")
        if paths:
            self.validate_files(token, paths)
        url, action, hidden, upload, allowed, buttons = entry
        if not isinstance(button, int) or not 0 <= button < len(buttons):
            raise SDOError("СДО не предоставила эту кнопку")
        fields = hidden.copy()
        for key, value in values.items():
            if not isinstance(value, str) or len(value) > 250_000 or key not in allowed or allowed[key] is not None and value not in allowed[key]:
                raise SDOError("Недопустимое значение поля")
            fields[key] = value
        if paths:
            if not upload:
                raise SDOError("В этой форме нельзя прикреплять файлы")
            max_files = int(upload.get("maxfiles", 0))
            if max_files > 0 and len(paths) + int(upload.get("filecount", 0)) > max_files:
                raise SDOError("Слишком много файлов для этой формы")
            for path in paths:
                self._upload(Path(path), upload, hidden["sesskey"])
                listing = upload.setdefault("list", [])
                if isinstance(listing, list):
                    listing.append({"filename": Path(path).name, "filepath": "/"})
                upload["filecount"] = int(upload.get("filecount", 0)) + 1
                logger.info("attachment_upload_ack")
        self._attempts.pop(token, None)
        module = self._quiz_modules.pop(token, "")
        self._quiz_nav.pop(token, None)
        self.pending.pop(token, None)
        label, name, value = buttons[button]
        if name:
            fields[name] = value
        source = urlparse(url)
        query_attempt = parse_qs(source.query).get("attempt", [""])[0]
        attempt = hidden.get("attempt") or query_attempt
        finishing = (urlparse(action).path == "/mod/quiz/processattempt.php"
                     and source.path in (ATTEMPT, "/mod/quiz/summary.php")
                     and attempt.isdecimal() and (not query_attempt or query_attempt == attempt)
                     and (fields.get("finishattempt") == "1"
                          or re.search(r"закончить попытку|завершить|отправить всё|finish attempt|submit all", label, re.I)))
        try:
            response = self.client._request("POST", action, data=fields)
        except SDONotFound:
            if finishing:
                raise QuizFinishNotFound(url, attempt, module) from None
            raise
        soup = BeautifulSoup(response.text, "html.parser")
        error = soup.select_one("#region-main .alert-danger, #region-main .error, #region-main .invalid-feedback:not([hidden])")
        if error and error.get_text(" ", strip=True):
            raise SDOError(error.get_text(" ", strip=True)[:350])
        if not self.client._logged_in(response.text):
            raise SDOError("СДО не подтвердила действие. Проверьте состояние задания перед повтором.")
        if upload and paths:
            logger.info("attachment_check_start")
            names = [Path(path).name for path in paths]
            direct_signals = self._collect_file_signals(soup)
            confirmed = all(any(filename in signal for signal in direct_signals) for filename in names)
            if not confirmed:
                try:
                    verified = self.client._get(url)
                except SDONotFound:
                    if finishing:
                        raise QuizFinishNotFound(url, attempt, module, response=response) from None
                    raise
                checked = BeautifulSoup(verified, "html.parser")
                signals = self._collect_file_signals(checked)
                confirmed = all(any(filename in signal for signal in signals) for filename in names)
            if not confirmed:
                dest_path = urlparse(response.url).path
                if finishing and dest_path in ("/mod/quiz/summary.php", "/mod/quiz/review.php"):
                    logger.info("attachment_finish_summary_ok")
                else:
                    logger.warning("attachment_not_confirmed")
                    raise SDOError("СДО приняла запрос, но не показала сохранённые файлы. Проверьте состояние задания перед повтором.")
        logger.info("activity_submit_ok attachments=%d", len(paths or ()))
        return response.url, soup

    def jump_quiz_page(self, token, target_page, values):
        entry = self.pending.get(token)
        if not entry:
            raise SDOError("Форма устарела. Откройте её заново.")
        nav_pages = self._quiz_nav.get(token, {})
        if type(target_page) is not int or target_page not in nav_pages:
            raise SDOError("СДО не разрешает переход к этой странице вопроса.")
        _, action, hidden, _, allowed, _ = entry
        if not isinstance(values, dict):
            raise SDOError("Недопустимые данные формы")
        fields = hidden.copy()
        for key, value in values.items():
            if not isinstance(value, str) or len(value) > 250_000 or key not in allowed or allowed[key] is not None and value not in allowed[key]:
                raise SDOError("Недопустимое значение поля")
            fields[key] = value
        fields["nextpage"] = str(target_page)
        fields.pop("finishattempt", None)
        response = self.client._request("POST", action, data=fields)
        soup = BeautifulSoup(response.text, "html.parser")
        error = soup.select_one("#region-main .alert-danger, #region-main .error, #region-main .invalid-feedback:not([hidden])")
        if error and error.get_text(" ", strip=True):
            raise SDOError(error.get_text(" ", strip=True)[:350])
        if not self.client._logged_in(response.text):
            raise SDOError("СДО не подтвердила переход между страницами теста.")
        actual_page = parse_qs(urlparse(response.url).query).get("page", ["0"])[0]
        if actual_page != str(target_page) and target_page in nav_pages:
            response = self.client._authenticated_response(nav_pages[target_page])
            if not self.client._logged_in(response.text):
                raise SDOError("СДО не подтвердила переход между страницами теста.")
            soup = BeautifulSoup(response.text, "html.parser")
        self._attempts.pop(token, None)
        self._quiz_modules.pop(token, None)
        self._quiz_nav.pop(token, None)
        self.pending.pop(token, None)
        return response.url, soup
