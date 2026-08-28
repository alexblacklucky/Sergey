#!/usr/bin/env python3
"""Трекер питания Сергея.

Команды:
    norms                       нормы КБЖУ (из профиля или расчёт)
    add "тарелка гречки, 2 яйца"  запись еды в дневник
        [--meal завтрак] [--date 2026-08-28] [--time 08:30]
    day [--date ...]            сводка за день
    week [--days 7]             сводка за неделю
    top [--days 30]             что Сергей ест чаще всего
    swap продукт                чем заменить
    меры продукт                какие домашние меры знает скрипт
    products [подстрока]        поиск в базе продуктов

Количество можно писать как удобно: «гречка 80», «тарелка гречки»,
«2 куска хлеба», «ложка масла», «яйцо 2шт», «200мл молока».
Без числа считается одна штука или одна порция.
"""
import argparse
import datetime as dt
import difflib
import os
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
LOGDIR = os.path.join(DATA, "log")

MACROS = ["ккал", "б", "ж", "у", "клетчатка"]


def load(name):
    path = os.path.join(DATA, name)
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def products():
    return load("products.yml").get("продукты", {}) or {}


def log_path(date):
    return os.path.join(LOGDIR, f"{date}.yml")


def load_day(date):
    path = log_path(date)
    if not os.path.exists(path):
        return None
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def today():
    return dt.date.today().isoformat()


# --- поиск продукта ---------------------------------------------------------

def norm_text(s):
    return " ".join(str(s).lower().replace("ё", "е").split())


def stem(word):
    """Основа слова без окончания: «гречки» и «гречка» дают одно и то же."""
    w = norm_text(word).strip(".,")
    return w[:-1] if len(w) >= 4 else w


def name_tokens(s):
    return [stem(t) for t in re.findall(r"[а-яa-z0-9%.]+", norm_text(s)) if t.strip(".")]


def match_tokens(query, cand):
    """Доля слов запроса, нашедших пару среди слов кандидата."""
    if not query:
        return 0.0
    hit = sum(1 for q in query if any(c.startswith(q) or q.startswith(c) for c in cand))
    return hit / len(query)


def find_product(name, db):
    """Ищем продукт по ключу, синониму или словоформе («оливкового масла»)."""
    q = norm_text(name)
    if not q:
        return None, None
    for key, p in db.items():
        names = [norm_text(key)] + [norm_text(s) for s in (p.get("синонимы") or [])]
        if q in names:
            return key, p
    qt = name_tokens(q)
    best, best_score = None, None
    for key, p in db.items():
        for cand in [key] + list(p.get("синонимы") or []):
            ct = name_tokens(cand)
            cov = match_tokens(qt, ct)
            if cov < 1.0:
                continue
            score = (cov, -abs(len(ct) - len(qt)), -len(cand))
            if best_score is None or score > best_score:
                best, best_score = (key, p), score
    if best:
        return best
    close = difflib.get_close_matches(q, [norm_text(k) for k in db], n=1, cutoff=0.8)
    if close:
        for key, p in db.items():
            if norm_text(key) == close[0]:
                return key, p
    return None, None


def item_macros(item, db):
    """КБЖУ одной позиции дневника. Возвращает (ключ, (граммы, макросы), ошибка)."""
    name = item.get("продукт", "")
    key, p = find_product(name, db)
    if p is None:
        return None, None, name
    if "г" in item:
        grams = float(item["г"])
    elif "шт" in item:
        piece = p.get("шт_г")
        if not piece:
            raise SystemExit(f"Для «{key}» не задан вес штуки (шт_г) в products.yml")
        grams = float(item["шт"]) * float(piece)
    elif "мл" in item:
        grams = float(item["мл"])  # для жидкостей считаем 1 мл ≈ 1 г
    else:
        raise SystemExit(f"У позиции «{name}» не указано количество (г / шт / мл)")
    k = grams / 100.0
    vals = {m: round(float(p.get(m, 0) or 0) * k, 1) for m in MACROS}
    return key, (grams, vals), None


def sum_day(day, db):
    total = {m: 0.0 for m in MACROS}
    rows, unknown = [], []
    for meal in day.get("приёмы", []) or []:
        for item in meal.get("еда", []) or []:
            key, res, miss = item_macros(item, db)
            if miss:
                unknown.append(miss)
                continue
            grams, vals = res
            rows.append((meal.get("приём", "—"), key, grams, vals, item.get("как")))
            for m in MACROS:
                total[m] += vals[m]
    return rows, {m: round(v, 1) for m, v in total.items()}, unknown


# --- нормы ------------------------------------------------------------------

def norms():
    prof = load("profile.yml")
    n = dict(prof.get("нормы") or {})
    if n.get("калории"):
        return n, "заданы вручную в profile.yml"

    a = prof.get("антропометрия") or {}
    act = prof.get("активность") or {}
    goal = prof.get("цель") or {}
    if any(v is None for v in [a.get("пол"), a.get("возраст"), a.get("рост_см"),
                               a.get("вес_кг"), act.get("коэффициент")]):
        return None, ("не хватает данных в profile.yml: "
                      "пол, возраст, рост, вес, коэффициент активности")

    w, h, age = float(a["вес_кг"]), float(a["рост_см"]), float(a["возраст"])
    bmr = 10 * w + 6.25 * h - 5 * age + (5 if norm_text(a["пол"]).startswith("м") else -161)
    tdee = bmr * float(act["коэффициент"])

    direction = norm_text(goal.get("направление") or "поддержание")
    delta = float(goal.get("темп_кг_в_неделю") or 0) * 7700 / 7
    kcal = tdee - delta if direction.startswith("похуд") else (
        tdee + delta if direction.startswith("набор") else tdee)
    floor = bmr * 1.05
    warn = None
    if kcal < floor:
        warn = (f"дефицит слишком крутой: {kcal:.0f} ккал ниже базового обмена "
                f"({bmr:.0f}), поднял до {floor:.0f}")
        kcal = floor

    prot = round(w * float(n.get("белок_г_на_кг") or 1.8))
    fat = round(w * float(n.get("жиры_г_на_кг") or 0.9))
    out = {
        "калории": round(kcal),
        "белок_г": prot,
        "жиры_г": fat,
        "углеводы_г": round((kcal - prot * 4 - fat * 9) / 4),
        "клетчатка_г": n.get("клетчатка_г") or 30,
        "вода_мл": n.get("вода_мл") or round(w * 30),
        "_bmr": round(bmr),
        "_tdee": round(tdee),
        "_warn": warn,
    }
    return out, f"расчёт: BMR {out['_bmr']} × активность = TDEE {out['_tdee']} ккал"


# --- домашние меры ----------------------------------------------------------

UNIT_ALIASES = {
    "": "г", "г": "г", "гр": "г", "g": "г", "грамм": "г", "грамма": "г",
    "граммов": "г", "грам": "г",
    "шт": "шт", "шт.": "шт", "штук": "шт", "штука": "шт", "штуки": "шт",
    "штучка": "шт", "штучки": "шт",
    "мл": "мл", "ml": "мл", "миллилитров": "мл",
    "ст.л.": "столовая ложка", "ст.л": "столовая ложка", "стл": "столовая ложка",
    "ст ложка": "столовая ложка", "ложка": "столовая ложка",
    "ложки": "столовая ложка", "ложек": "столовая ложка",
    "ч.л.": "чайная ложка", "ч.л": "чайная ложка", "чл": "чайная ложка",
    "ч ложка": "чайная ложка",
}


def known_measures(key, product):
    """Меры, доступные продукту: общие → по группе → по продукту."""
    m = load("порции.yml")
    out = dict(m.get("общие") or {})
    out.update((m.get("по_группе") or {}).get(product.get("группа", ""), {}) or {})
    out.update((m.get("по_продукту") or {}).get(key, {}) or {})
    return out


def normalize_unit(raw, key, product):
    """Приводим написанное Сергеем к единице: г / шт / мл / домашняя мера."""
    u = norm_text(raw)
    if u in UNIT_ALIASES:
        return UNIT_ALIASES[u]
    avail = {norm_text(k): k for k in known_measures(key, product)}
    if u in avail:
        return avail[u]
    for full, original in avail.items():           # «тарелки», «куска», «дольки»
        if u.startswith(full[:max(4, len(full) - 2)]):
            return original
    close = difflib.get_close_matches(u, list(avail), n=1, cutoff=0.7)
    return avail[close[0]] if close else None


def to_item(key, product, qty, unit):
    """Позиция дневника: всегда в граммах, с пометкой «как» для наглядности."""
    if unit in ("шт", "мл", "г"):
        return {"продукт": key, unit: qty}
    per = known_measures(key, product).get(unit)
    if per is None:
        return None
    return {"продукт": key, "г": round(qty * float(per), 1), "как": f"{qty:g} {unit}"}


# --- разбор строки еды ------------------------------------------------------

NUM = re.compile(r"^(\d+(?:[.,]\d+)?)\s*([а-яa-z.]*)$", re.I)


def take_qty(words):
    """Вынимаем количество: «200мл», «2», «1.5». Токен с % — это не количество."""
    for i, w in enumerate(words):
        if "%" in w:
            continue
        m = NUM.match(norm_text(w))
        if m:
            qty = float(m.group(1).replace(",", "."))
            return qty, m.group(2), words[:i] + words[i + 1:]
    return None, "", words


def parse_chunk(chunk, db):
    """«2 куска хлеба ржаного» → (ключ, продукт, количество, единица)."""
    words = chunk.split()
    qty, glued_unit, rest = take_qty(words)
    explicit_qty = qty is not None
    qty = 1.0 if qty is None else qty

    best, bad_unit = None, None
    for a in range(len(rest)):
        for b in range(len(rest), a, -1):
            key, p = find_product(" ".join(rest[a:b]), db)
            if p is None:
                continue
            leftover = " ".join(rest[:a] + rest[b:]).strip()
            raw_unit = glued_unit or leftover
            unit = normalize_unit(raw_unit, key, p) if raw_unit else None
            if raw_unit and unit is None:
                bad_unit = (key, p, raw_unit)
                continue
            if unit is None:                      # единицу не писали
                if explicit_qty and p.get("шт_г") and qty <= 5:
                    unit = "шт"                   # «2 сосиски» — это штуки
                elif explicit_qty:
                    unit = "г"                    # «гречка 80» — это граммы
                elif p.get("шт_г"):
                    unit = "шт"                   # «банан» — одна штука
                elif "порция" in known_measures(key, p):
                    unit = "порция"
                else:
                    unit = "г"
                    qty = 100.0
            score = (b - a, bool(raw_unit))
            if best is None or score > best[0]:
                best = (score, key, p, qty, unit)
    if best is None:
        if bad_unit:
            key, p, raw_unit = bad_unit
            avail = ", ".join(sorted(known_measures(key, p)))
            return None, (f"не знаю меру «{raw_unit}» для «{key}» — "
                          f"добавь её в data/порции.yml. Сейчас есть: {avail}")
        return None, f"нет в базе: «{chunk}» — добавь продукт в data/products.yml"
    _, key, p, qty, unit = best
    item = to_item(key, p, qty, unit)
    if item is None:
        avail = ", ".join(sorted(known_measures(key, p)))
        return None, f"не знаю меру «{unit}» для «{key}». Есть: {avail}"
    return item, None


def parse_items(text, db):
    items, problems = [], []
    for chunk in re.split(r"[,;+]|\s+и\s+", text):
        chunk = chunk.strip(" .")
        if not chunk:
            continue
        item, problem = parse_chunk(chunk, db)
        (problems if problem else items).append(problem or item)
    return items, problems


# --- вывод ------------------------------------------------------------------

def fmt_totals(t):
    return (f"{t['ккал']:.0f} ккал | Б {t['б']:.1f} | Ж {t['ж']:.1f} | "
            f"У {t['у']:.1f} | клетчатка {t['клетчатка']:.1f}")


def cmd_norms(_args):
    n, why = norms()
    if not n:
        print(f"Сергей, нормы пока не посчитать — {why}")
        return 1
    print(f"Нормы Сергея ({why}):")
    print(f"  калории:   {n['калории']}")
    print(f"  белок:     {n['белок_г']} г")
    print(f"  жиры:      {n['жиры_г']} г")
    print(f"  углеводы:  {n['углеводы_г']} г")
    print(f"  клетчатка: {n['клетчатка_г']} г")
    print(f"  вода:      {n['вода_мл']} мл")
    if n.get("_warn"):
        print(f"  ! {n['_warn']}")
    return 0


def cmd_add(args):
    db = products()
    items, problems = parse_items(args.text, db)
    for p in problems:
        print("!", p)
    if not items:
        return 1
    date = args.date or today()
    day = load_day(date) or {"дата": date, "приёмы": [], "вода_мл": 0, "заметки": ""}
    meal_name = args.meal or "перекус"
    for meal in day["приёмы"]:
        if meal.get("приём") == meal_name:
            meal.setdefault("еда", []).extend(items)
            break
    else:
        meal = {"приём": meal_name, "еда": items}
        if args.time:
            meal["время"] = args.time
        day["приёмы"].append(meal)
    os.makedirs(LOGDIR, exist_ok=True)
    with open(log_path(date), "w", encoding="utf-8") as f:
        yaml.safe_dump(day, f, allow_unicode=True, sort_keys=False)
    print(f"Записал в {os.path.relpath(log_path(date), ROOT)} → {meal_name}: "
          + ", ".join(i["продукт"] for i in items))
    return cmd_day(argparse.Namespace(date=date))


def cmd_day(args):
    date = getattr(args, "date", None) or today()
    day = load_day(date)
    if day is None:
        print(f"Сергей, за {date} записей нет.")
        return 1
    db = products()
    rows, total, unknown = sum_day(day, db)
    print(f"День {date}")
    cur = None
    for meal, key, grams, vals, how in rows:
        if meal != cur:
            print(f"  {meal}:")
            cur = meal
        name = f"{key} ({how})" if how else key
        print(f"    {name:<34} {grams:>6.0f} г  {vals['ккал']:>6.0f} ккал  "
              f"Б {vals['б']:>5.1f}  Ж {vals['ж']:>5.1f}  У {vals['у']:>5.1f}")
    for u in unknown:
        print(f"  ! нет в базе: {u}")
    print(f"  ИТОГО: {fmt_totals(total)}")
    if day.get("вода_мл"):
        print(f"  вода: {day['вода_мл']} мл")
    n, _ = norms()
    if n:
        print(f"  ОСТАЛОСЬ до нормы: {n['калории'] - total['ккал']:.0f} ккал | "
              f"Б {n['белок_г'] - total['б']:.1f} | Ж {n['жиры_г'] - total['ж']:.1f} | "
              f"У {n['углеводы_г'] - total['у']:.1f}")
    return 0


def each_day(days):
    start = dt.date.today() - dt.timedelta(days=days - 1)
    for i in range(days):
        d = (start + dt.timedelta(days=i)).isoformat()
        day = load_day(d)
        if day:
            yield d, day


def cmd_week(args):
    db = products()
    totals, count = {m: 0.0 for m in MACROS}, 0
    for d, day in each_day(args.days):
        _, t, _ = sum_day(day, db)
        count += 1
        for m in MACROS:
            totals[m] += t[m]
        print(f"{d}  {fmt_totals(t)}")
    if not count:
        print(f"Сергей, за последние {args.days} дн. записей нет.")
        return 1
    print(f"\nСреднее за {count} дн.: {fmt_totals({m: totals[m] / count for m in MACROS})}")
    n, _ = norms()
    if n:
        print(f"Норма:               {n['калории']} ккал | Б {n['белок_г']} | "
              f"Ж {n['жиры_г']} | У {n['углеводы_г']}")
    return 0


def cmd_top(args):
    db = products()
    freq, grams = {}, {}
    for _, day in each_day(args.days):
        seen = set()
        for meal in day.get("приёмы", []) or []:
            for item in meal.get("еда", []) or []:
                key, res, miss = item_macros(item, db)
                if miss:
                    continue
                if key not in seen:
                    freq[key] = freq.get(key, 0) + 1
                    seen.add(key)
                grams[key] = grams.get(key, 0) + res[0]
    if not freq:
        print(f"Сергей, за {args.days} дн. данных нет — нечего анализировать.")
        return 1
    print(f"Чаще всего за {args.days} дн.:")
    for key, c in sorted(freq.items(), key=lambda kv: -kv[1])[:20]:
        print(f"  {key:<28} {c:>3} дн.   всего {grams[key]:.0f} г")
    return 0


def cmd_swap(args):
    db = products()
    key, p = find_product(args.product, db)
    if not p:
        print(f"Сергей, «{args.product}» нет в базе.")
        return 1
    prefs = load("preferences.yml")
    print(f"{key}: {p['ккал']} ккал | Б {p['б']} | Ж {p['ж']} | У {p['у']} (на 100 г)")
    alts = list(p.get("аналоги") or [])
    for rule in prefs.get("замены") or []:
        if norm_text(rule.get("вместо", "")) == norm_text(key):
            alts += [a for a in (rule.get("на") or []) if a not in alts]
    if not alts:
        print("  аналоги не заданы — добавь их в products.yml или preferences.yml")
        return 0
    print("  Аналоги:")
    for a in alts:
        ak, ap = find_product(a, db)
        if ap:
            print(f"    {ak:<26} {ap['ккал']:>4} ккал ({ap['ккал'] - p['ккал']:+.0f}) | "
                  f"Б {ap['б']} | Ж {ap['ж']} | У {ap['у']}")
        else:
            print(f"    {a} (нет в базе)")
    return 0


def cmd_measures(args):
    db = products()
    key, p = find_product(args.product, db)
    if not p:
        print(f"Сергей, «{args.product}» нет в базе.")
        return 1
    print(f"Меры для «{key}» (сколько граммов в одной):")
    for name, g in sorted(known_measures(key, p).items()):
        print(f"  {name:<18} {float(g):>6.1f} г  ≈ {float(p['ккал']) * float(g) / 100:>5.0f} ккал")
    if p.get("шт_г"):
        print(f"  {'шт':<18} {float(p['шт_г']):>6.1f} г")
    return 0


def cmd_products(args):
    db = products()
    q = norm_text(args.query or "")
    for key, p in sorted(db.items()):
        hay = norm_text(key + " " + " ".join(p.get("синонимы") or []))
        if q and q not in hay:
            continue
        print(f"{key:<28} {p['ккал']:>4} ккал  Б {p['б']:>5}  Ж {p['ж']:>5}  "
              f"У {p['у']:>5}  [{p.get('группа', '-')}]")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Трекер питания Сергея")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("norms").set_defaults(func=cmd_norms)

    a = sub.add_parser("add")
    a.add_argument("text")
    a.add_argument("--meal", "-m")
    a.add_argument("--date", "-d")
    a.add_argument("--time", "-t")
    a.set_defaults(func=cmd_add)

    d = sub.add_parser("day")
    d.add_argument("--date", "-d")
    d.set_defaults(func=cmd_day)

    w = sub.add_parser("week")
    w.add_argument("--days", type=int, default=7)
    w.set_defaults(func=cmd_week)

    t = sub.add_parser("top")
    t.add_argument("--days", type=int, default=30)
    t.set_defaults(func=cmd_top)

    s = sub.add_parser("swap")
    s.add_argument("product")
    s.set_defaults(func=cmd_swap)

    mm = sub.add_parser("меры")
    mm.add_argument("product")
    mm.set_defaults(func=cmd_measures)

    p = sub.add_parser("products")
    p.add_argument("query", nargs="?")
    p.set_defaults(func=cmd_products)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
