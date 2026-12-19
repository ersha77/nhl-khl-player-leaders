# Игроки из России и других стран в НХЛ за 20 сезонов

Учебный проект Grade Analytica. Сравниваем результативность игроков из России и других стран в регулярных сезонах НХЛ с 2006/07 по 2025/26: голы, передачи и очки, отдельно для всех полевых игроков, нападающих и защитников.

## Пересборка

Из корня репозитория, Python 3.10 или новее, без сторонних пакетов:

```sh
python3 scripts/build.py
```

При первой сборке нужен интернет: скрипт скачивает CSV Hockey Databank (2006/07–2007/08) и [MoneyPuck](https://moneypuck.com/data.htm) (2008/09–2025/26) в локальный кэш `data/raw/`. Зафиксированные справочники [Wikidata (CC0)](https://www.wikidata.org/wiki/Wikidata:Licensing) связывают игроков между источниками и с местами рождения. MoneyPuck используется в некоммерческих целях с указанием источника. Исходные CSV и построчные производные не публикуются.

- [Результаты](reports/report.html) и [отчёт о настройке агента](reports/harness.html).
- `data/processed/`: справочник страны рождения, манифест источников, проверка покрытия, итоговые рейтинги и агрегаты.
- [План](PLAN.md) и [независимое ревью](PLAN_REVIEW.md).

Сравнение строится по современной стране места рождения. Если покрытие по конкретному срезу недостаточно или игрок с неизвестной страной может изменить топ, отчёт показывает причину вместо такого топа.

The information used herein was obtained free of charge from and is copyrighted by the Hockey Databank project. For more information about the Hockey Databank project please visit [http://sports.groups.yahoo.com/group/hockey-databank](http://sports.groups.yahoo.com/group/hockey-databank).
