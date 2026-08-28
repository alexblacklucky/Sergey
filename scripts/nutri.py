#!/usr/bin/env python3
"""Трекер питания Сергея.

Команды:
    norms                       нормы КБЖУ (из профиля или расчёт)
    add "овсянка 60, яйцо 2шт"  запись еды в дневник
        [--meal завтрак] [--date 2026-08-28] [--time 08:30]
    day [--date ...]            сводка за день
    week [--days 7]             сводка за неделю
    top [--days 30]             что Сергей ест чаще всего
    swap продукт                чем заменить
    products [подстрока]        поиск в базе продуктов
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


# --- продукты ---------------------------------------------------------------

def find_product(name, db):
    """Ищем продукт по ключу, синониму или похожему названию."""
    q = name.strip().lower()
    if q in db:
        return q, db[q]
    for key, p in db.items():
        syn = [s.lower() for s in (p.get("синонимы") or [])]
        if q in syn:
            return key, p
    for key in db:
        if q in key.lower():
            return key, db[key]
    close = difflib.get_close_matches(q, list(db), n=1, cutoff=0.75)
    if close:
        return close[0], db[close[0]]
    return None, None


def item_macros(item, db):
    """КБЖУ одной позиции дневника. Возвращает (граммы, {макрос: значение})."""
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
    rows = []
    unknown = []
    for meal in day.get("приёмы", []) or []:
        for item in meal.get("еда", []) or []:
            key, res, miss = item_macros(item, db)
            if miss:
                unknown.append(miss)
                continue
            grams, vals = res
            rows.append((meal.get("приём", "—"), key, grams, vals))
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
    need = [a.get("пол"), a.get("возраст"), a.get("рост_см"), a.get("вес_кг"),
            act.get("коэффициент")]
    if any(v is None for v in need):
        return None, ("не хватает данных в profile.yml: "
                      "пол, возраст, рост, вес, коэффициент активности")

    w, h, age = float(a["вес_кг"]), float(a["рост_см"]), float(a["возраст"])
    bmr = 10 * w + 6.25 * h - 5 * age + (5 if str(a["пол"]).lower().startswith("м") else -161)
    tdee = bmr * float(act["коэффициент"])

    rate = goal.get("темп_кг_в_неделю") or 0
    direction = (goal.get("направление") or "поддержание").lower()
    delta = float(rate) * 7700 / 7
    if direction.startswith("похуд"):
        kcal = tdee - delta
    elif direction.startswith("набор"):
        kcal = tdee + delta
    else:
        kcal = tdee

    prot = round(w * float(n.get("белок_г_на_кг") or 1.8))
    fat = round(w * float(n.get("жиры_г_на_кг") or 0.9))
    carbs = round((kcal - prot * 4 - fat * 9) / 4)
    out = {
        "калории": round(kcal),
        "белок_г": prot,
        "жиры_г": fat,
        "углеводы_г": carbs,
        "клетчатка_г": n.get("клетчатка_г") or 30,
        "вода_мл": n.get("вода_мл") or round(w * 30),
        "_bmr": round(bmr),
        "_tdee": round(tdee),
    }
    return out, f"расчёт: BMR {out['_bmr']} × активность = TDEE {out['_tdee']} ккал"


# --- разбор строки еды ------------------------------------------------------

QTY = re.compile(r"^(.*?)[\s]*(\d+[.,]?\d*)\s*(г|гр|g|шт|штук[иа]?|мл|ml)?$", re.I)


def parse_items(text, db):
    items, problems = [], []
    for chunk in re.split(r"[,;]|\s+и\s+", text):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = QTY.match(chunk)
        if not m:
            problems.append(f"не понял количество: «{chunk}»")
            continue
        name, qty, unit = m.group(1).strip(), float(m.group(2).replace(",", ".")), (m.group(3) or "г").lower()
        key, p = find_product(name, db)
        if p is None:
            problems.append(f"нет в базе: «{name}» — добавь в data/products.yml")
            continue
        if unit.startswith("шт"):
            items.append({"продукт": key, "шт": qty})
        elif unit in ("мл", "ml"):
            items.append({"продукт": key, "мл": qty})
        else:
            items.append({"продукт": key, "г": qty})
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
    for meal, key, grams, vals in rows:
        if meal != cur:
            print(f"  {meal}:")
            cur = meal
        print(f"    {key:<28} {grams:>6.0f} г  {vals['ккал']:>6.0f} ккал  "
              f"Б {vals['б']:>5.1f}  Ж {vals['ж']:>5.1f}  У {vals['у']:>5.1f}")
    for u in unknown:
        print(f"  ! нет в базе: {u}")
    print(f"  ИТОГО: {fmt_totals(total)}")
    if day.get("вода_мл"):
        print(f"  вода: {day['вода_мл']} мл")
    n, _ = norms()
    if n:
        left = {
            "ккал": n["калории"] - total["ккал"],
            "б": n["белок_г"] - total["б"],
            "ж": n["жиры_г"] - total["ж"],
            "у": n["углеводы_г"] - total["у"],
        }
        print(f"  ОСТАЛОСЬ до нормы: {left['ккал']:.0f} ккал | Б {left['б']:.1f} | "
              f"Ж {left['ж']:.1f} | У {left['у']:.1f}")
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
    avg = {m: totals[m] / count for m in MACROS}
    print(f"\nСреднее за {count} дн.: {fmt_totals(avg)}")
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
        if str(rule.get("вместо", "")).lower() == key:
            alts += [a for a in (rule.get("на") or []) if a not in alts]
    if not alts:
        print("  аналоги не заданы — добавь их в products.yml или preferences.yml")
        return 0
    print("  Аналоги:")
    for a in alts:
        ak, ap = find_product(a, db)
        if ap:
            d = ap["ккал"] - p["ккал"]
            print(f"    {ak:<26} {ap['ккал']:>4} ккал ({d:+.0f}) | Б {ap['б']} | Ж {ap['ж']} | У {ap['у']}")
        else:
            print(f"    {a} (нет в базе)")
    return 0


def cmd_products(args):
    db = products()
    q = (args.query or "").lower()
    for key, p in sorted(db.items()):
        hay = key + " " + " ".join(p.get("синонимы") or [])
        if q and q not in hay.lower():
            continue
        print(f"{key:<28} {p['ккал']:>4} ккал  Б {p['б']:>5}  Ж {p['ж']:>5}  У {p['у']:>5}  [{p.get('группа','-')}]")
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

    p = sub.add_parser("products")
    p.add_argument("query", nargs="?")
    p.set_defaults(func=cmd_products)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
