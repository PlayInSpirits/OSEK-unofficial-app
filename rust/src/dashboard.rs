use crate::sdo_pages::college_url;
use scraper::{ElementRef, Html};
use serde_json::{Value, json};

const NOTIFICATIONS: &str = "/message/output/popup/notifications.php";

fn items<'a>(value: &'a Value, key: &str) -> impl Iterator<Item = &'a Value> {
    value[key]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|item| item.is_object())
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(value) => *value,
        Value::Number(value) => value.as_f64().is_some_and(|value| value != 0.0),
        Value::String(value) => !value.is_empty(),
        Value::Array(value) => !value.is_empty(),
        Value::Object(value) => !value.is_empty(),
    }
}

fn plain_text(value: &str, separator: &str) -> String {
    let html = Html::parse_fragment(value);
    html.root_element()
        .descendants()
        .filter_map(|node| {
            let text = node.value().as_text()?.trim();
            if text.is_empty()
                || node
                    .ancestors()
                    .filter_map(ElementRef::wrap)
                    .any(|element| {
                        matches!(element.value().name(), "script" | "style" | "template")
                    })
            {
                return None;
            }
            Some(text)
        })
        .collect::<Vec<_>>()
        .join(separator)
}

pub fn deadlines(data: &Value) -> Vec<Value> {
    items(data, "events")
        .filter_map(|event| {
            let url = college_url(event.get("url").map_or(Some(""), Value::as_str)?)?;
            Some(json!({
                "title": event["name"].as_str().unwrap_or("Задание"),
                "when": event["timesort"],
                "url": url.as_str()
            }))
        })
        .collect()
}

pub fn notifications(data: &Value) -> Result<Value, &'static str> {
    let unread = data["unreadcount"]
        .as_u64()
        .ok_or("invalid SDO unread notification count")?;
    let items: Vec<_> = items(data, "notifications")
        .map(|item| {
            let address = ["contexturl", "url"]
                .into_iter()
                .find_map(|key| item[key].as_str().filter(|value| !value.is_empty()));
            let url = address
                .and_then(college_url)
                .unwrap_or_else(|| college_url(NOTIFICATIONS).unwrap());
            let body = ["fullmessagehtml", "fullmessage"]
                .into_iter()
                .find_map(|key| item[key].as_str().filter(|value| !value.is_empty()))
                .unwrap_or_default();
            json!({
                "id": item["id"],
                "read": truthy(&item["read"]) || truthy(&item["timeread"]),
                "title": plain_text(item["subject"].as_str().unwrap_or("Уведомление"), " "),
                "time": item["timecreated"],
                "url": url.as_str(),
                "body": plain_text(body, "\n")
            })
        })
        .collect();
    Ok(json!({"items": items, "unread": unread}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_deadlines_and_ignores_foreign_and_malformed_rows() {
        let data = json!({"events": [null, {"name": "Вне СДО", "url": "https://elsewhere.test/"},
            {"name": "Сдать работу", "url": "/mod/assign/view.php?id=3", "timesort": 120}]});
        assert_eq!(
            deadlines(&data),
            vec![json!({
                "title": "Сдать работу", "url": "https://sdo.i-spo.ru/mod/assign/view.php?id=3", "when": 120
            })]
        );
    }

    #[test]
    fn formats_notifications_as_plain_text_and_keeps_links_on_sdo() {
        let data = json!({"unreadcount": 1, "notifications": [{
            "id": 3, "timeread": 42, "subject": "<b>Заголовок</b> &amp; пояснение",
            "contexturl": "https://elsewhere.test/", "url": "/my/",
            "fullmessagehtml": "<p>Строка</p><script>alert(1)</script><p>Вторая</p>"
        }, {"id": 4, "fullmessage": "Ещё одно"}]});
        let result = notifications(&data).unwrap();
        assert_eq!(result["unread"], 1);
        assert_eq!(result["items"][0]["title"], "Заголовок & пояснение");
        assert_eq!(result["items"][0]["body"], "Строка\nВторая");
        assert_eq!(result["items"][0]["read"], true);
        assert_eq!(
            result["items"][0]["url"],
            format!("https://sdo.i-spo.ru{NOTIFICATIONS}")
        );
        assert_eq!(result["items"][1]["read"], false);
        assert!(notifications(&json!({"unreadcount": "1"})).is_err());
    }
}
