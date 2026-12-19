from datetime import date

from busstats.formatting import (
    localize_status_uk,
    parse_day_token,
    split_destination_and_day,
    split_destination_and_days_count,
    split_telegram_message,
)


def test_parse_day_tokens() -> None:
    today = date(2026, 12, 18)  # Friday

    s_today = parse_day_token("сьогодні", today)
    assert s_today is not None and s_today.target_date == date(2026, 12, 18)

    s_tom = parse_day_token("завтра", today)
    assert s_tom is not None and s_tom.target_date == date(2026, 12, 19)

    s_date = parse_day_token("25.12", today)
    assert s_date is not None and s_date.target_date == date(2026, 12, 25)

    s_next_year = parse_day_token("05.01", today)
    assert s_next_year is not None and s_next_year.target_date == date(2027, 1, 5)

    s_fri = parse_day_token("пт", today)
    assert s_fri is not None and s_fri.target_date is None and s_fri.weekday == 4


def test_split_destination_and_day() -> None:
    today = date(2026, 12, 18)

    dest, spec = split_destination_and_day("Старий Добротвір пт", today)
    assert dest == "Старий Добротвір"
    assert spec is not None and spec.weekday == 4

    dest2, spec2 = split_destination_and_day("Луцьк 25.12", today)
    assert dest2 == "Луцьк"
    assert spec2 is not None and spec2.target_date == date(2026, 12, 25)

    dest3, spec3 = split_destination_and_day("Рава-Руська", today)
    assert dest3 == "Рава-Руська"
    assert spec3 is None


def test_split_destination_and_days_count() -> None:
    assert split_destination_and_days_count("Луцьк") == ("Луцьк", 14)
    assert split_destination_and_days_count("Старий Добротвір 7") == ("Старий Добротвір", 7)


def test_split_telegram_message_preserves_pre_tags() -> None:
    lines = ["<pre>"] + [f"0{i}:00  10  12  11" for i in range(50)] + ["</pre>"]
    text = "\n".join(lines)
    chunks = split_telegram_message(text, max_len=250)
    assert len(chunks) > 1
    for c in chunks:
        assert c.count("<pre>") == c.count("</pre>")


def test_localize_status_uk_translates_all_site_statuses() -> None:
    assert localize_status_uk("at_platform", "На платформе 10 (прибыл 11:05)", platform="10", arrived_platform_time="11:05") == "на платформі 10 (прибув 11:05)"
    assert localize_status_uk("at_platform", "На платформе (прибыл 15:22)") == "на платформі (прибув 15:22)"
    assert localize_status_uk("other", "По прибытии") == "по прибутті"
    assert localize_status_uk("other", "Билеты распроданы") == "квитки розпродано"
    assert localize_status_uk("other", "Задержка") == "затримується"
    assert localize_status_uk("on_sale", "В продаже") == "у продажу"
    assert localize_status_uk("cancelled", "Отменён") == "скасовано"
    assert localize_status_uk("suspended", "Временно не курсирует") == "тимч. не курсує"
    assert localize_status_uk("departed", "Отбыл 14:35 17.12.26", actual_dep_time="14:35", delay_minutes=7) == "виїхав 14:35 (+7 хв)"

