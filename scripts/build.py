"""Build the public research outputs from local MoneyPuck and Wikidata data."""

import csv
import json
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from hashlib import sha1
from html import escape
from string import Template

from sources import ROOT, YEARS, load_countries, load_study_stats

SLICES = {"all": "Все полевые", "forwards": "Нападающие", "defense": "Защитники"}
METRICS = {"goals": "Голы", "assists": "Передачи", "points": "Очки"}
GROUPS = {"ru": "Россия", "other": "Все остальные страны"}
RUSSIA = "Q159"
PROCESSED = ROOT / "data/processed"


@dataclass(frozen=True)
class PlayerLink:
    name: str
    player_id: str

    def html(self):
        if not self.player_id.isdecimal():
            raise ValueError(f"Invalid NHL player ID: {self.player_id}")
        return (f'<a href="https://www.nhl.com/player/{self.player_id}" target="_blank" '
                f'rel="noopener noreferrer">{escape(self.name)}</a>')


def slices(position):
    if position in {"C", "L", "R", "LW", "RW", "F"}:
        return "all", "forwards"
    if position == "D":
        return "all", "defense"
    if position == "G":
        raise ValueError("Unexpected goalie in skater source")
    return ("all",)


def csv_output(name, fields, rows):
    with (PROCESSED / name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def top(records):
    ordered = sorted(records, key=lambda row: (-row[0], row[1]))
    return [row for row in ordered if len(ordered) <= 10 or row[0] >= ordered[9][0]]


def page(title, body):
    template = ROOT / ".opencode/skills/html-report/template.html"
    return Template(template.read_text(encoding="utf-8")).substitute(title=escape(title), body=body)


def table(headers, rows, highlighted_rows=()):
    heading = "".join(f'<th scope="col">{escape(str(value))}</th>' for value in headers)
    body = []
    for index, row in enumerate(rows):
        cells = [f"<td>{value.html() if isinstance(value, PlayerLink) else escape(str(value))}</td>" for value in row]
        if index in highlighted_rows:
            cells[-1] = f'<td class="best-result"><strong>{escape(str(row[-1]))}</strong> <span>Лидер</span></td>'
        body.append("<tr>" + "".join(cells) + "</tr>")
    return f'<div class="scroll"><table><thead><tr>{heading}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def build():
    review = (ROOT / "PLAN_REVIEW.md").read_text()
    plan = (ROOT / "PLAN.md").read_bytes()
    blob = sha1(f"blob {len(plan)}\0".encode() + plan).hexdigest()
    if "**Вердикт: `APPROVED`.**" not in review or f"`{blob}`" not in review:
        raise ValueError("Current PLAN.md must have an independent APPROVED review")
    stats, crosswalk, manifest = load_study_stats()
    countries = load_countries({player for _, player in stats})
    PROCESSED.mkdir(parents=True, exist_ok=True)
    csv_output("databank_ids.csv", ("databank_id", "nhl_id", "person", "evidence"),
               [crosswalk[player] for player in sorted(crosswalk)])
    csv_output("birth_countries.csv", ("player_id", "person", "place", "country", "country_name"),
               [countries[player] for player in sorted(countries)])
    (PROCESSED / "sources.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    with (ROOT / "data/birth_country_corrections.csv").open(encoding="utf-8", newline="") as file:
        for row in csv.DictReader(file):
            player = countries[row["player_id"]]
            if player["country"] and player["country"] != row["country"]:
                raise ValueError(f"Country correction conflicts with Wikidata: {row['player_id']}")
            player.update(country=row["country"], country_name=row["country_name"])

    coverage = defaultdict(lambda: [0, 0, 0, 0])
    totals = defaultdict(lambda: [0, 0, 0, 0])
    names = {}
    for (year, player), (name, position, games, goals, assists, points) in sorted(stats.items()):
        names[player] = name
        known = bool(countries[player]["country"])
        for role in slices(position):
            for column, value in enumerate((1, int(known), games, games if known else 0)):
                coverage[year, role][column] += value
            for column, value in enumerate((games, goals, assists, points)):
                totals[role, player][column] += value

    coverage_rows = []
    cleared = dict.fromkeys(SLICES, True)
    for year in YEARS:
        for role in SLICES:
            players, known, games, known_games = coverage[year, role]
            passed = players > 0 and games > 0 and known * 100 >= 98 * players and known_games * 100 >= 99 * games
            cleared[role] &= passed
            coverage_rows.append(dict(season=year, slice=role, players=players, known_players=known,
                                      games=games, known_games=known_games, passed=passed))
    csv_output("coverage.csv", tuple(coverage_rows[0]), coverage_rows)

    public_rankings = []
    comparisons = []
    country_rows = []
    for role in SLICES:
        by_country = defaultdict(lambda: [0, 0, 0, 0, 0])
        by_group = defaultdict(list)
        for (player_role, player), values in totals.items():
            if player_role != role:
                continue
            country = countries[player]["country"]
            group = "ru" if country == RUSSIA else "other" if country else "unknown"
            by_group[group].append((player, values))
            if country:
                for column, value in enumerate((1, *values)):
                    by_country[country][column] += value
        if cleared[role]:
            country_labels = {row["country"]: row["country_name"] for row in countries.values()}
            for country, (players, games, goals, assists, points) in by_country.items():
                country_rows.append(dict(slice=role, country=country_labels[country], players=players,
                    games=games, goals=goals, assists=assists, points=points,
                    goals_per_game=round(goals/games, 6), assists_per_game=round(assists/games, 6),
                    points_per_game=round(points/games, 6), small=players < 20 or games < 500))
        for group in GROUPS:
            for column, metric in enumerate(METRICS, 1):
                result = dict(slice=role, group=group, metric=metric, status="ok", overlap="", total_size="", rate_size="")
                rankings = {}
                for mode in ("total", "rate"):
                    candidates = [
                        (Fraction(values[column], values[0] if mode == "rate" else 1), player, values)
                        for player, values in by_group[group]
                        if mode == "total" or values[0] >= 200
                    ]
                    unknown = [
                        Fraction(values[column], values[0] if mode == "rate" else 1)
                        for _, values in by_group["unknown"]
                        if mode == "total" or values[0] >= 200
                    ]
                    ranked = top(candidates)
                    if unknown and (len(ranked) < 10 or max(unknown) >= ranked[9][0]):
                        result["status"] = "unknown_top"
                    rankings[mode] = ranked
                if not cleared[role]:
                    result["status"] = "coverage"
                if result["status"] == "ok":
                    result["total_size"] = len(rankings["total"])
                    result["rate_size"] = len(rankings["rate"])
                    result["overlap"] = len({row[1] for row in rankings["total"]} & {row[1] for row in rankings["rate"]})
                    for mode, ranked in rankings.items():
                        previous = None
                        for index, (value, player, values) in enumerate(ranked, 1):
                            if value != previous:
                                rank = index
                            previous = value
                            public_rankings.append(dict(slice=role, group=group, metric=metric, mode=mode,
                                rank=rank, player_id=player, player=names[player], country=countries[player]["country_name"],
                                games=values[0], total=values[column], per_game=round(values[column]/values[0], 6)))
                comparisons.append(result)

    csv_output("rankings.csv", ("slice", "group", "metric", "mode", "rank", "player_id", "player", "country",
                               "games", "total", "per_game"), public_rankings)
    csv_output("comparisons.csv", tuple(comparisons[0]), comparisons)
    csv_output("countries.csv", ("slice", "country", "players", "games", "goals", "assists", "points",
                                "goals_per_game", "assists_per_game", "points_per_game", "small"), country_rows)
    write_reports(coverage_rows, comparisons, public_rankings, country_rows, manifest)
    print(f"{len(stats)} строк игрок × сезон, {sum(cleared.values())}/3 срезов прошли проверку покрытия, "
          f"{sum(row['status'] == 'ok' for row in comparisons)}/18 сравнений прошли проверки.")


def write_reports(coverage, comparisons, rankings, countries, manifest):
    title = "Игроки из России и других стран в НХЛ"
    published = sum(row["status"] == "ok" for row in comparisons)
    leaders = sorted((row for row in rankings if row["slice"] == "all" and row["rank"] == 1),
                     key=lambda row: (tuple(METRICS).index(row["metric"]), row["mode"] != "total", row["group"] != "ru"))
    goal_leaders = [row for row in leaders if row["metric"] == "goals" and row["mode"] == "total"]
    body = ""
    if goal_leaders:
        leader = max(goal_leaders, key=lambda row: row["total"])
        body = f"""<article class="hero"><p>НХЛ · 20 регулярных сезонов · 2006/07–2025/26</p>
<h2>{escape(leader["player"])}: {leader["total"]} голов</h2><p>Первое место по голам среди игроков
с известной страной рождения за выбранный период.</p></article>"""
    body += """<nav aria-label="Разделы отчёта"><a href="#all">Все полевые</a>
<a href="#forwards">Нападающие</a><a href="#defense">Защитники</a>
<a href="#method">Как считали</a><a href="harness.html">Как устроена сборка</a></nav>"""
    body += f"""<article><p>Двадцать регулярных сезонов: 2006/07–2025/26. Источники:
<a href="https://github.com/rippinrobr/hockey-databank">Hockey Databank</a> (2006/07–2007/08),
<a href="https://moneypuck.com/data.htm">MoneyPuck.com</a> (2008/09–2025/26) и
<a href="https://www.wikidata.org/">Wikidata</a> (место рождения).</p>
<p>Сравнение по современной стране места рождения. Опубликовано сравнений: {published} из {len(comparisons)}.</p></article>"""
    body += """<article><h2>Карьерный рекорд Александра Овечкина</h2>
<p>Овечкин — <a href="https://records.nhl.com/records/skater-records/goals/most-goals-career">рекордсмен НХЛ
по голам в регулярных чемпионатах</a>. По <a href="https://www.nhl.com/player/alex-ovechkin-8471214">профилю НХЛ</a>
у него было <strong>929 голов</strong> к концу сезона 2025/26. Из них <strong>877</strong> — в двадцати
регулярных сезонах 2006/07–2025/26, ещё <strong>52</strong> — в дебютном сезоне 2005/06.
Карьерный итог приведён для справки; рейтинг ниже ограничен выбранными сезонами.</p></article>"""
    if len({row["group"] for row in goal_leaders}) == len(GROUPS):
        maximum = max(row["total"] for row in goal_leaders)
        body += "<article><h2>Лучшие снайперы по группам</h2>"
        for row in goal_leaders:
            label = f'{GROUPS[row["group"]]} · {row["player"]}'
            body += f'<label class="bar"><span>{escape(label)}</span><meter value="{row["total"]}" max="{maximum}"></meter><span>{row["total"]}</span></label>'
        body += "</article>"
    if leaders:
        results = defaultdict(list)
        for index, row in enumerate(leaders):
            value = Fraction(row["total"], row["games"] if row["mode"] == "rate" else 1)
            results[row["metric"], row["mode"]].append((index, row["group"], value))
        highlighted = set()
        for entries in results.values():
            if len({group for _, group, _ in entries}) == len(GROUPS):
                best = max(value for _, _, value in entries)
                highlighted.update(index for index, _, value in entries if value == best)
        body += ("<h2>Лидеры среди всех полевых игроков</h2>"
                 "<p>Цветом отмечен лучший результат из двух групп по каждой метрике: отдельно по сумме и за матч.</p>")
        body += table(("Группа", "Метрика", "Рейтинг", "Игрок", "Результат"),
            ((GROUPS[r["group"]], METRICS[r["metric"]], "По сумме" if r["mode"] == "total" else "За матч",
              PlayerLink(r["player"], r["player_id"]), r["total"] if r["mode"] == "total" else f'{r["per_game"]:.3f}') for r in leaders),
            highlighted_rows=highlighted)
    if published:
        bars = []
        for row in sorted(comparisons, key=lambda row: (tuple(SLICES).index(row["slice"]),
                          tuple(METRICS).index(row["metric"]), row["group"] != "ru")):
            if row["status"] != "ok":
                continue
            label = f'{SLICES[row["slice"]]} · {GROUPS[row["group"]]} · {METRICS[row["metric"]]}'
            total = row["total_size"]
            overlap = row["overlap"]
            if total:
                bars.append(f'<label>{escape(label)} <meter value="{overlap}" max="{total}">{overlap}/{total}</meter> '
                            f'{overlap} из {total}</label><br>')
        body += ("<article><h2>Сколько игроков попали в оба топа: по сумме и за матч</h2>"
                 "<p>Например, «6 из 10» означает, что шесть игроков из топа по сумме за 20 сезонов "
                 "попали и в топ по этому же показателю за матч. В рейтинг за матч входят игроки "
                 "с минимум 200 матчами в своём срезе.</p>" + "".join(bars) + "</article>")
    for role, role_name in SLICES.items():
        body += f'<h2 id="{role}">{role_name}</h2>'
        for metric, metric_name in METRICS.items():
            by_group = {row["group"]: row for row in comparisons if (row["slice"], row["metric"]) == (role, metric)}
            opened = " open" if (role, metric) == ("all", "goals") else ""
            body += f"<details{opened}><summary>{metric_name} · Россия и остальные страны</summary>"
            for mode, heading in (("total", "По сумме"), ("rate", "За матч")):
                body += f'<h3>{heading}</h3><div class="comparison">'
                for group, group_name in GROUPS.items():
                    comparison = by_group[group]
                    body += f"<section><h4>{group_name}</h4>"
                    if comparison["status"] == "ok":
                        selected = (row for row in rankings if (row["slice"], row["group"], row["metric"], row["mode"])
                                    == (role, group, metric, mode))
                        body += table(("Место", "Игрок", "Страна рождения", "Матчи", "Сумма", "За матч"),
                            ((r["rank"], PlayerLink(r["player"], r["player_id"]), r["country"], r["games"], r["total"], f'{r["per_game"]:.3f}') for r in selected))
                    else:
                        text = ("Порог покрытия страны не пройден." if comparison["status"] == "coverage"
                                else "Игрок с неизвестной страной может изменить топ.")
                        body += f'<p class="notice">{text}</p>'
                    body += "</section>"
                body += "</div>"
            body += "</details>"
        selected = sorted((row for row in countries if row["slice"] == role), key=lambda row: (-row["points"], row["country"]))
        if selected:
            body += "<details><summary>Сравнение отдельных стран</summary>" + table(
                ("Страна рождения", "Игроки", "Матчи", "Голы", "Передачи", "Очки", "Голы / матч", "Передачи / матч", "Очки / матч", "Малая группа"),
                ((r["country"], r["players"], r["games"], r["goals"], r["assists"], r["points"],
                  f'{r["goals_per_game"]:.3f}', f'{r["assists_per_game"]:.3f}',
                  f'{r["points_per_game"]:.3f}', "Да" if r["small"] else "") for r in selected)) + "</details>"
    source_dates = []
    for label, url, files in (
        ("Hockey Databank", "https://github.com/rippinrobr/hockey-databank", manifest["databank_files"]),
        ("MoneyPuck", "https://moneypuck.com/data.htm", manifest["moneypuck"]),
    ):
        dates = sorted({row["snapshot_date_utc"] for row in files})
        period = dates[0] if len(dates) == 1 else f"{dates[0]} — {dates[-1]}"
        source_dates.append(f'<li><a href="{url}">{label}</a>: {period} (UTC).</li>')
    body += '<h2 id="method">Как считали</h2><p>Даты выгрузки игровых данных:</p><ul>' + "".join(source_dates)
    body += """</ul><p>Адреса файлов, даты и контрольные суммы есть в <a href="../data/processed/sources.json">манифесте</a>.
Суммировали сезонные итоги игроков. Темп — сумма показателя,
делённая на сумму матчей. В индивидуальные топы по темпу входят игроки с не менее чем 200 матчами в срезе.
Равенства на границе топ-10 включены. Средний показатель страны взвешен по матчам.
Малая группа — меньше 20 игроков или 500 матчей игроков. Одна недостающая страна рождения сверена
по <a href="https://www.nhl.com/player/justin-holl-8475718">официальному профилю Джастина Холла</a>;
источник правки указан в <a href="../data/birth_country_corrections.csv">справочнике</a>.</p>
<h2>Ограничения</h2><p>Страна рождения не измеряет гражданство, национальность или спортивное
представительство. Игроки с неизвестной страной исключены из обеих групп. Проверяем минимум 98% игроков
и 99% матчей по каждому сезону и позиции, а также возможность попадания неизвестных в топ.</p>
<p>В исследовании учтены полевые игроки в опубликованных сезонных файлах двух источников.
Для первых двух сезонов использован Hockey Databank: 858 и 852 игрока, как в контрольных
данных НХЛ. В 2016/17 и 2021/22 в файлах MoneyPuck на одного игрока меньше, чем в контрольном
счётчике NHL Stats. Сезон Овечкина 2016/17 <a href="../data/stat_corrections.csv">сверен и исправлен</a>
по официальному профилю: 33 гола вместо 32.</p>"""
    body += f"""<p>В контрольном сезоне 2008/09 сравнили {manifest['overlap_2008_players']} сопоставленных игроков:
у {manifest['overlap_2008_stat_differences']} различается хотя бы один из четырёх показателей
(матчи, голы, передачи, очки). В трёх точечных проверках НХЛ подтвердила значения Databank:
<a href="https://www.nhl.com/player/pavel-datsyuk-8467514">Дацюк</a> — 81 матч и 65 передач против 80 и 64 у MoneyPuck,
<a href="https://www.nhl.com/player/brent-burns-8470613">Бёрнс</a> — 59 матчей против 60,
<a href="https://www.nhl.com/player/daniel-alfredsson-8460621">Альфредссон</a> — 24 гола против 25.
Для 2008/09 по плану использован MoneyPuck; такие расхождения могут менять близкие места.
Покрытие страны считается относительно выбранных сезонных файлов.</p>
<article lang="en"><p>The information used herein was obtained free of charge from and is
copyrighted by the Hockey Databank project. For more information about the
Hockey Databank project please visit
<a href="http://sports.groups.yahoo.com/group/hockey-databank">http://sports.groups.yahoo.com/group/hockey-databank</a>.</p></article>"""
    body += table(("Сезон", "Срез", "Игроки со страной", "Матчи со страной", "Порог"),
        ((f"{r['season']}/{(r['season'] + 1) % 100:02}", SLICES[r["slice"]],
          f"{r['known_players']}/{r['players']}", f"{r['known_games']}/{r['games']}",
          "Да" if r["passed"] else "Нет") for r in coverage))
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "report.html").write_text(page(title, body), encoding="utf-8")
    harness = """<article class="hero"><h2>От вопроса до воспроизводимого отчёта</h2>
<p>Пользователь → OpenCode и модель → AGENTS.md и PLAN.md → plan-reviewer и html-report →
scripts/ → data/ → reports/.</p><p><a href="report.html">К результатам исследования</a></p></article>"""
    harness += "<h2>Компоненты проекта</h2>" + table(("Компонент", "Тип", "Где настроен", "Что делает", "Зачем", "Права и ограничения"), (
        ("build", "Основной агент", "opencode.json", "Ведёт работу в OpenCode", "Координирует этапы проекта", "Отдельные права и модель проектом не заданы; действуют настройки среды."),
        ("AGENTS.md", "Правила", "AGENTS.md", "Останавливает сбор до APPROVED", "Отделяет проверки источника от полной выгрузки", "Инструкции, не системные права."),
        ("plan-reviewer", "Субагент", ".opencode/agents/plan-reviewer.md", "Проверяет план и источники точечными запросами", "Независимый вердикт в PLAN_REVIEW.md", "По инструкции не делает полный сбор; отдельные tool permissions не заданы."),
        ("html-report", "Скилл", ".opencode/skills/html-report/SKILL.md и template.html", "Задаёт сборку и проверку HTML", "Один шаблон для обоих отчётов", "Скилл не выдаёт дополнительных прав."),
        ("Python и HTTP", "Сборка", "scripts/build.py и scripts/sources.py", "Получает публичные CSV, соединяет справочники, считает рейтинги", "Пересборка одной командой", "Чтение публичных источников и запись файлов в data/ и reports/; токены не нужны."),
    ))
    harness += """<h2>Что не подключено</h2><p>Отдельный MCP не нужен: Python получает файлы по HTTP.
Нет пользовательских команд OpenCode: сборка запускается одной командой из README.
У проекта нет закреплённой модели; используется выбранная в OpenCode.</p>"""
    (reports / "harness.html").write_text(page("Как устроена работа с агентом", harness), encoding="utf-8")


if __name__ == "__main__":
    build()
