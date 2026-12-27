use reqwest::Url;
use scraper::{ElementRef, Html, Selector};
use serde::Serialize;
use std::collections::HashSet;

const HOST: &str = "sdo.i-spo.ru";

pub(crate) fn college_url(href: &str) -> Option<Url> {
    let url = Url::parse("https://sdo.i-spo.ru/").ok()?.join(href).ok()?;
    let authority = href
        .split_once("://")
        .map(|(_, value)| value)
        .or_else(|| href.strip_prefix("//"));
    if authority.is_some_and(|value| {
        value
            .split(['/', '?', '#'])
            .next()
            .is_some_and(|host| host.contains(['@', ':']))
    }) {
        return None;
    }
    (url.scheme() == "https"
        && url.host_str() == Some(HOST)
        && url.port().is_none()
        && url.username().is_empty()
        && url.password().is_none())
    .then_some(url)
}

fn text(element: ElementRef) -> String {
    element
        .text()
        .map(str::trim)
        .filter(|text| !text.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

#[derive(Serialize)]
pub struct Course {
    id: i64,
    title: String,
    url: String,
}

pub fn courses(source: &str) -> Vec<Course> {
    let page = Html::parse_document(source);
    let links = Selector::parse("a[href*='/course/view.php?']").unwrap();
    let course_links = Selector::parse("a[href*='/course/view.php?id=']").unwrap();
    let program = page
        .select(&links)
        .filter_map(|item| college_url(item.attr("href")?))
        .find_map(|url| {
            let (_, value) = url
                .query_pairs()
                .find(|(key, value)| key == "pid" && !value.is_empty())?;
            value
                .bytes()
                .all(|byte| byte.is_ascii_digit())
                .then(|| value.into_owned())
        });

    let mut seen = HashSet::new();
    page.select(&course_links)
        .filter_map(|item| {
            let mut url = college_url(item.attr("href")?)?;
            let id = url
                .query_pairs()
                .find(|(key, value)| key == "id" && !value.is_empty())?
                .1
                .trim()
                .parse()
                .ok()?;
            let title = match item.attr("title") {
                Some(title) if !title.is_empty() => title.to_owned(),
                _ => text(item),
            };
            if title.is_empty() || !seen.insert(id) {
                return None;
            }
            if let Some(program) = &program
                && !url
                    .query_pairs()
                    .any(|(key, value)| key == "pid" && !value.is_empty())
            {
                let pairs: Vec<_> = url
                    .query_pairs()
                    .filter(|(_, value)| !value.is_empty())
                    .map(|(key, value)| (key.into_owned(), value.into_owned()))
                    .collect();
                url.query_pairs_mut()
                    .clear()
                    .extend_pairs(pairs)
                    .append_pair("pid", program);
            }
            Some(Course {
                id,
                title,
                url: url.into(),
            })
        })
        .collect()
}

#[derive(Serialize)]
pub struct Event {
    title: String,
    when: String,
    description: String,
    url: String,
    kind: String,
    id: String,
}

pub fn events(source: &str) -> Vec<Event> {
    let page = Html::parse_document(source);
    let events = Selector::parse("[data-type='event'][data-event-id]").unwrap();
    let titles = Selector::parse("h3.name").unwrap();
    let dates = Selector::parse("a[href*='calendar/view.php?view=day']").unwrap();
    let descriptions = Selector::parse(".description-content").unwrap();
    page.select(&events)
        .filter_map(|item| {
            let date = item.select(&dates).next()?;
            let url = college_url(date.attr("href")?)?;
            Some(Event {
                title: text(item.select(&titles).next()?),
                when: text(date.parent().and_then(ElementRef::wrap)?),
                description: item
                    .select(&descriptions)
                    .next()
                    .map(text)
                    .unwrap_or_default(),
                url: url.into(),
                kind: item.attr("data-event-eventtype").unwrap_or_default().into(),
                id: item.attr("data-event-id")?.into(),
            })
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_foreign_origins_credentials_and_explicit_ports() {
        for url in [
            "https://outside.test/path",
            "https://user@sdo.i-spo.ru/path",
            "https://sdo.i-spo.ru:443/path",
            "//sdo.i-spo.ru:443/path",
            "http://sdo.i-spo.ru/path",
        ] {
            assert!(college_url(url).is_none(), "accepted {url}");
        }
        assert_eq!(
            college_url("/course/view.php?id=8").unwrap().host_str(),
            Some(HOST)
        );
    }
}

pub fn login_token(source: &str) -> Option<String> {
    let page = Html::parse_document(source);
    let field = Selector::parse("input[name='logintoken']").unwrap();
    let node = page.select(&field).next()?;
    Some(node.attr("value").unwrap_or_default().to_owned())
}

#[derive(Serialize)]
pub struct Profile {
    name: String,
    avatar: String,
}

pub fn profile(source: &str) -> Result<Profile, &'static str> {
    let page = Html::parse_document(source);
    let name = Selector::parse(".usermenu .usertext").unwrap();
    let avatar = Selector::parse(".usermenu img.userpicture").unwrap();
    let avatar = match page
        .select(&avatar)
        .next()
        .and_then(|node| node.attr("src"))
    {
        Some(src) if !src.is_empty() => college_url(src).ok_or("invalid SDO avatar URL")?.into(),
        _ => String::new(),
    };
    Ok(Profile {
        name: page.select(&name).next().map(text).unwrap_or_default(),
        avatar,
    })
}

#[cfg(test)]
mod login_tests {
    use super::*;

    #[test]
    fn reads_login_token_and_rejects_external_avatar() {
        assert_eq!(
            login_token("<input name=logintoken value='a&amp;b'>").as_deref(),
            Some("a&b")
        );
        assert!(login_token("<input name=username>").is_none());
        assert!(
            profile(
                "<div class=usermenu><img class=userpicture src='https://elsewhere.test/a'></div>"
            )
            .is_err()
        );
    }
}
