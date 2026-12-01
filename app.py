"""Калькулятор налоговой нагрузки: ИП и ООО, УСН / ОСНО / АУСН. Правила 2026 года.

Запуск: streamlit run app.py
"""
import math

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# ---------------------------------------------------------------------------
# Параметры 2026 года (сверяйте с актуальными НПА перед использованием)
# ---------------------------------------------------------------------------
IP_FIXED = 57_390            # фиксированные взносы ИП за себя
IP_1PCT_THRESHOLD = 300_000  # 1% с дохода свыше этой суммы
IP_1PCT_CAP = 321_818        # максимум взноса 1%

NDFL_SCALE = [(2_400_000, 0.13), (5_000_000, 0.15), (20_000_000, 0.18),
              (50_000_000, 0.20), (math.inf, 0.22)]
DIV_SCALE = [(2_400_000, 0.13), (math.inf, 0.15)]

VAT = 0.22                   # общая ставка НДС
USN_VAT_FREE = 20_000_000    # до этого дохода УСН освобождена от НДС
USN_VAT5_LIMIT = 272_500_000 # до этого дохода — НДС 5%, выше — 7%
USN_LIMIT = 490_500_000      # лимит дохода для УСН
USN_STAFF = 130              # лимит численности для УСН

AUSN_LIMIT = 60_000_000
AUSN_STAFF = 5
AUSN_MIN = 0.03              # минимальный налог на АУСН «Доходы минус расходы»

INS_BASE = 2_979_000         # предельная база по страховым взносам на 1 сотрудника
MROT = 27_093
INJURY = 0.002               # взносы «на травматизм», минимальный класс риска

# Параметры, которые различаются по годам. Выбранный год подставляется в константы выше
# (set_year), остальные ставки и лимиты на 2027 год ещё не утверждены — берутся как в 2026.
YEAR_PARAMS = {
    2026: dict(IP_FIXED=57_390, IP_1PCT_CAP=321_818, USN_VAT_FREE=20_000_000),
    # ст. 430 НК (в ред. 259-ФЗ): 61 154 ₽ и предел 1% 342 923 ₽; порог ст. 145 для УСН — 20 млн ₽:
    # Федеральный закон от 04.07.2026 № 228-ФЗ сохранил 20 млн ₽ на 2026–2029 годы (15 млн — с 2030, 10 млн — с 2031)
    2027: dict(IP_FIXED=61_154, IP_1PCT_CAP=342_923, USN_VAT_FREE=20_000_000),
}
CALC_YEAR = 2026

# Порог освобождения УСН от НДС (п. 1 ст. 145 НК в ред. 425-ФЗ и Федерального закона от 04.07.2026 № 228-ФЗ):
# год освобождения → порог дохода за прошлый год и за текущий год. На дефлятор не умножается.
USN_VAT_FREE_BY_YEAR = {2026: 20_000_000, 2027: 20_000_000, 2028: 20_000_000, 2029: 20_000_000,
                        2030: 15_000_000, 2031: 10_000_000}


def set_year(year: int):
    global CALC_YEAR
    CALC_YEAR = year
    globals().update(YEAR_PARAMS[year])
    globals()["USN_VAT_FREE"] = USN_VAT_FREE_BY_YEAR[year]


# ПСН: лимит доходов по году (подп. 1 п. 6 ст. 346.45 НК в ред. 425-ФЗ), с 2028 года — 10 млн ₽.
# При совмещении с УСН складывается выручка по обоим режимам.
PSN_LIMITS = {2026: 20_000_000, 2027: 15_000_000, 2028: 10_000_000}
PSN_YEARS = tuple(PSN_LIMITS)
PSN_STAFF = 15
PSN_RATE = 0.06
MONTHS_IN = ["январе", "феврале", "марте", "апреле", "мае", "июне", "июле", "августе",
             "сентябре", "октябре", "ноябре", "декабре"]

# Общепит: освобождение от НДС по подп. 38 п. 3 ст. 149 НК. Условия — по итогам прошлого года.
FOOD_LIMIT = 3_000_000_000   # доходы за прошлый год, все поступления
FOOD_SHARE = 70              # доля доходов от услуг общепита, не менее, %
# Послабление 104-ФЗ: с 01.04.2026 по 31.12.2026 без условия о зарплате, если освобождение по ст. 145
# на УСН или право на ПСН утрачено с 01.01.2026 и доход за 2025 год не больше 60 млн ₽
FOOD_SOFT_LIMIT = 60_000_000
FOOD_SOFT_MONTHS = 9         # апрель — декабрь 2026 года
FOOD_TAG = " · льгота общепита"

COMPONENTS = ["Налог", "Патент", "НДС", "Взносы ИП за себя", "Взносы за сотрудников",
              "НДФЛ с дивидендов", "Потери без НДС", "Доплата зарплаты"]
OPTIONAL = ("Патент", "Потери без НДС", "Доплата зарплаты")  # графы, которые прячутся, если везде ноль
# справочно, в нагрузку не входят: зарплата и во сколько она обходится вместе со взносами на каждой системе
SALARY_COLS = ["Зарплата", "Зарплата со взносами"]


def rub(x: float) -> str:
    return f"{x:,.0f} ₽".replace(",", " ")


def progressive(amount: float, scale) -> float:
    """Налог по прогрессивной шкале."""
    tax, lower = 0.0, 0.0
    for upper, rate in scale:
        if amount <= lower:
            break
        tax += (min(amount, upper) - lower) * rate
        lower = upper
    return tax


def ip_own_contrib(base_1pct: float) -> float:
    """Взносы ИП за себя: фиксированная часть + 1% свыше 300 000 ₽."""
    extra = min(max(base_1pct - IP_1PCT_THRESHOLD, 0) * 0.01, IP_1PCT_CAP)
    return IP_FIXED + extra


def pct(rate: float) -> str:
    """0.075 → «7,5%»."""
    return f"{rate * 100:g}%".replace(".", ",")


def staff_contrib(payroll: float, staff: int, msp: bool):
    """Взносы с ФОТ по средней зарплате на сотрудника: (сумма, как посчитано)."""
    if payroll <= 0 or staff <= 0:
        return 0.0, ""
    per = payroll / staff
    each = f" на каждого из {staff} сотрудников" if staff > 1 else ""
    if msp:
        threshold = 1.5 * MROT * 12
        main = min(per, threshold) * 0.30 + max(per - threshold, 0) * 0.15
        how = (f"зарплата {rub(per)}{each}: до {rub(threshold)} (1,5 МРОТ × 12) × 30%"
               + (f", сверх — {rub(per - threshold)} × 15%" if per > threshold else ""))
    else:
        main = min(per, INS_BASE) * 0.30 + max(per - INS_BASE, 0) * 0.151
        how = (f"зарплата {rub(per)}{each} × 30%"
               + (f" (до {rub(INS_BASE)}), сверх — {rub(per - INS_BASE)} × 15,1%" if per > INS_BASE else ""))
    how += f" + {rub(per)} × 0,2% «на травматизм»"
    if staff > 1:
        how += f"; × {staff} чел."
    return (main + per * INJURY) * staff, how


def progressive_how(amount: float, scale) -> str:
    """Как считается налог по шкале: «2 400 000 ₽ × 13% + (X − 2 400 000 ₽) × 15%»."""
    parts, lower = [], 0.0
    for upper, rate in scale:
        if amount <= lower:
            break
        if lower == 0:
            parts.append(f"{rub(min(amount, upper))} × {pct(rate)}")
        else:
            parts.append(f"({rub(min(amount, upper))} − {rub(lower)}) × {pct(rate)}")
        lower = upper
    return " + ".join(parts) if parts else "прибыли нет — налога нет"


def own_contrib_steps(steps, base_1pct: float, base_how: str) -> float:
    """Взносы ИП за себя с расшифровкой. Возвращает сумму."""
    extra = min(max(base_1pct - IP_1PCT_THRESHOLD, 0) * 0.01, IP_1PCT_CAP)
    steps.append(("Взносы ИП за себя: фиксированные", f"сумма на {CALC_YEAR} год по ст. 430 НК, одинакова для всех ИП", IP_FIXED))
    steps.append(("Взносы ИП за себя: 1%",
                  f"({base_how} − {rub(IP_1PCT_THRESHOLD)}) × 1%, но не больше {rub(IP_1PCT_CAP)}", extra))
    steps.append(("Взносы ИП за себя, всего", f"{rub(IP_FIXED)} + {rub(extra)}", IP_FIXED + extra))
    return IP_FIXED + extra


def dividend_steps(steps, profit: float, profit_how: str) -> float:
    """Чистая прибыль ООО к выплате и НДФЛ с дивидендов. Возвращает НДФЛ."""
    profit = max(profit, 0)
    steps.append(("Чистая прибыль к выплате дивидендами", profit_how, profit))
    ndfl = progressive(profit, DIV_SCALE)
    steps.append(("НДФЛ с дивидендов", "шкала для дивидендов: 13% с первых 2 400 000 ₽, 15% со всего, что больше. "
                  "Расчёт: " + progressive_how(profit, DIV_SCALE), ndfl))
    return ndfl


def input_steps(steps, p):
    steps.append(("Выручка за год", "поле «Выручка за год (с НДС)» — вся сумма от покупателей; "
                                    "если НДС есть, он внутри неё", p["income"]))
    steps.append(("Расходы", "поле «Расходы за год»", p["expenses"]))
    if p.get("raised_from") is not None:
        steps.append(("Зарплата сотрудников (поднята для льготы общепита)",
                      f"средняя зарплата по классу 56 в регионе {rub(p['food']['region'])} × 12 мес. × "
                      f"{p['staff']} чел.; без повышения — {rub(p['raised_from'])}", p["payroll"]))
    elif p["payroll"]:
        steps.append(("Зарплата сотрудников", "поле «Зарплата сотрудников за год (начислено)»", p["payroll"]))


def food_steps(steps, p, ex: float):
    """Выручка, освобождённая от НДС как услуги общепита: (облагаемая выручка, доля освобождения)."""
    income = p["income"]
    if not ex:
        return income
    f = p["food"]
    months = f["months"]
    free = income * ex
    how = (f"{rub(income)} × {f['share']}% — доля выручки от услуг общепита (поле «Доля выручки от общепита "
           "в этом году»). Освобождается только она")
    if months < 12:
        how += f"; × {months} из 12 месяцев (послабление 104-ФЗ действует с апреля по декабрь)"
    steps.append(("Выручка общепита, освобождённая от НДС (подп. 38 п. 3 ст. 149 НК)",
                  how + " — НДС в ней нет, вся сумма остаётся доходом", free))
    steps.append(("Выручка, облагаемая НДС",
                  f"{rub(income)} − {rub(free)}: остальная выручка — не услуги общепита (продажа товаров, "
                  "упакованной продукции навынос, алкоголь и т. п.) — с неё НДС платится как обычно", income - free))
    return income - free


def vat22_steps(steps, p, ex: float = 0.0):
    """НДС 22% с вычетом: (НДС к уплате, выручка без НДС, расходы без НДС).
    ex — доля выручки, освобождённой от НДС (общепит): входной НДС по ней к вычету не принимается."""
    income, expenses = p["income"], p["expenses"]
    taxed = food_steps(steps, p, ex)
    out_vat = taxed * VAT / (1 + VAT)
    steps.append(("НДС начисленный 22%", f"{rub(taxed)} × 22 ÷ 122 (НДС, который сидит в выручке)", out_vat))
    deduct = p["input_vat"] * (1 - ex)
    if ex:
        steps.append(("НДС входящий (вычет)",
                      f"входящий НДС {rub(p['input_vat'])} × {pct(1 - ex)} — доля облагаемой выручки (раздельный "
                      f"учёт, п. 4.1 ст. 170 НК); остальные {rub(p['input_vat'] - deduct)} к вычету не принимаются "
                      "и остаются в расходах", deduct))
    else:
        steps.append(("НДС входящий (вычет)",
                      "поле «в т.ч. входящий НДС к вычету» — НДС из счетов поставщиков, он уже входит в расходы",
                      deduct))
    vat = out_vat - deduct
    steps.append(("НДС к уплате", f"{rub(out_vat)} − {rub(deduct)}", vat))
    inc, exp = income - out_vat, expenses - deduct
    steps.append(("Выручка без НДС", f"{rub(income)} − {rub(out_vat)}", inc))
    steps.append(("Расходы без НДС", f"{rub(expenses)} − {rub(deduct)}", exp))
    return vat, inc, exp


def staff_steps(steps, p) -> float:
    sc, how = staff_contrib(p["payroll"], p["staff"], p["msp"])
    if sc:
        steps.append(("Взносы за сотрудников", how, sc))
    return sc


# ---------------------------------------------------------------------------
# Расчёт режимов. Шаг расчёта — (что считаем, откуда берём и как считаем, сумма)
# ---------------------------------------------------------------------------
def result(form, regime, comps, steps, problems, p):
    base_pay = p["payroll"] if p.get("raised_from") is None else p["raised_from"]
    if p.get("raised_from") is not None:
        comps["Доплата зарплаты"] = p["payroll"] - p["raised_from"]
        steps = steps + [("Доплата зарплаты до средней по региону",
                          f"{rub(p['payroll'])} − {rub(p['raised_from'])}: расход ради льготы, считаем в нагрузке, "
                          "чтобы сравнение с вариантами без льготы было честным", comps["Доплата зарплаты"])]
    total = sum(comps.values())
    pbt = p["income"] - p["expenses"] - base_pay
    pay, sc = p["payroll"], comps.get("Взносы за сотрудников", 0.0)
    if pay:
        steps = steps + [("Зарплата сотрудников вместе со взносами",
                          f"зарплата {rub(pay)} + взносы с неё {rub(sc)}"
                          + (" (на этой системе взносов нет)" if not sc else "")
                          + " — во сколько зарплата обходится бизнесу", pay + sc)]
    names = {"Налог": "налог", "Патент": "патент", "НДС": "НДС", "Взносы ИП за себя": "взносы ИП",
             "Взносы за сотрудников": "взносы за сотрудников", "НДФЛ с дивидендов": "НДФЛ с дивидендов",
             "Потери без НДС": "скидка клиентам", "Доплата зарплаты": "доплата зарплаты"}
    used = [f"{names[k]} {rub(v)}" for k, v in comps.items() if v]
    steps = steps + [
        ("Налоговая нагрузка", " + ".join(used) if used else "налогов нет", total),
        ("Налоговая нагрузка, % от выручки", f"{rub(total)} ÷ {rub(p['income'])} × 100",
         f"{total / p['income'] * 100:.1f}%".replace(".", ",") if p["income"] else "—"),
        ("Прибыль до налогов", f"выручка {rub(p['income'])} − расходы {rub(p['expenses'])}"
                               + (f" − зарплата {rub(base_pay)}" if base_pay else "")
                               + (" (без повышения, доплата — в нагрузке)" if p.get("raised_from") is not None else ""),
         pbt),
        ("Чистая прибыль после налогов",
         f"{rub(pbt)} − налоговая нагрузка без НДФЛ с дивидендов {rub(total - comps['НДФЛ с дивидендов'])}",
         pbt - total + comps["НДФЛ с дивидендов"]),
    ]
    if form == "ООО":
        steps.append(("Чистая прибыль собственнику ООО",
                      f"{rub(pbt - total + comps['НДФЛ с дивидендов'])} − НДФЛ с дивидендов "
                      f"{rub(comps['НДФЛ с дивидендов'])}", pbt - total))
    return {
        "Форма": form,
        "Режим": regime,
        "Название": f"{form} · {regime}",
        **comps,
        "Итого": total,
        "% от дохода": total / p["income"] * 100 if p["income"] else 0.0,
        "Прибыль до налогов": pbt,
        "Чистая прибыль": pbt - total + comps["НДФЛ с дивидендов"],
        "Собственнику": pbt - total,
        "Зарплата": pay,
        "Зарплата со взносами": pay + sc,
        "Доступен": not problems,
        "Причины": problems,
        "Шаги": steps,
    }


def vat_loss(p, vat_rate: float) -> float:
    """Скидка, которую потребуют клиенты-плательщики НДС за отсутствие вычета."""
    if not p["clients_vat"]:
        return 0.0
    return p["income"] * p["vat_discount"] / 100 * (1 - vat_rate / VAT)


def vat_loss_step(steps, p, vat_rate, comps):
    comps["Потери без НДС"] = vat_loss(p, vat_rate)
    if comps["Потери без НДС"]:
        steps.append(("Скидка клиентам за работу без полного НДС",
                      f"{rub(p['income'])} × {p['vat_discount']}% (поле «Скидка…») × (1 − {pct(vat_rate)} ÷ 22%)",
                      comps["Потери без НДС"]))


def vat_prev(p) -> float:
    """Доход за прошлый год для освобождения от НДС; не указан — берётся выручка этого года."""
    return p.get("vat_prev") or p["income"]


def vat_free(p) -> bool:
    """Освобождение от НДС на УСН на весь год: доход за прошлый год и выручка этого года не больше порога."""
    return vat_prev(p) <= USN_VAT_FREE and p["income"] <= USN_VAT_FREE


def calc_usn(p, form, obj, vat_mode, food=False):
    """obj: 'Д' или 'ДР'; vat_mode: None (освобождение), 'reduced' (5/7%), 'full' (22%);
    food — выручка общепита освобождена от НДС по подп. 38 п. 3 ст. 149 НК."""
    if food:
        p = food_payroll(p)
    income, payroll, staff = p["income"], p["payroll"], p["staff"]
    comps = dict.fromkeys(COMPONENTS, 0.0)
    steps, problems = [], []
    input_steps(steps, p)
    ex = food_exempt(p) if food else 0.0
    if food:
        problems += p["food"]["problems"]

    if vat_mode is None:
        inc, exp, vat_rate = income, p["expenses"], 0.0
        steps.append(("НДС", f"не платится: доход за прошлый год {rub(vat_prev(p))} и выручка этого года "
                             f"не больше {rub(USN_VAT_FREE)} — освобождение (п. 1 ст. 145 НК, 228-ФЗ)", 0.0))
        if not vat_free(p):
            problems.append(f"доход выше {rub(USN_VAT_FREE)} — освобождение от НДС не действует")
        title_vat = ""
    elif vat_mode == "reduced":
        vat_rate = 0.05 if income <= USN_VAT5_LIMIT else 0.07
        k = round(vat_rate * 100)
        taxed = food_steps(steps, p, ex)
        comps["НДС"] = taxed * vat_rate / (1 + vat_rate)
        inc, exp = income - comps["НДС"], p["expenses"]
        if taxed:
            steps.append((f"НДС {k}% к уплате", f"{rub(taxed)} × {k} ÷ {100 + k} (вычетов на этой ставке нет; "
                                                "ставка — по всем доходам)", comps["НДС"]))
            steps.append(("Выручка без НДС", f"{rub(income)} − {rub(comps['НДС'])}", inc))
        else:
            steps.append(("НДС к уплате", "не начисляется: вся выручка освобождена от НДС, "
                                          "доход для УСН — вся сумма выручки", 0.0))
        title_vat = f" + НДС {k}%"
    else:
        vat_rate = VAT
        comps["НДС"], inc, exp = vat22_steps(steps, p, ex)
        title_vat = " + НДС 22%"
    if food:
        title_vat += FOOD_TAG
        vat_rate *= 1 - ex

    if income > USN_LIMIT:
        problems.append(f"доход выше лимита УСН {rub(USN_LIMIT)}")
    if staff > USN_STAFF:
        problems.append(f"сотрудников больше {USN_STAFF}")

    sc = staff_steps(steps, p)
    comps["Взносы за сотрудников"] = sc

    rate_d, mark_d, rate_dr, mark_dr = p["usn_rates"][form]
    rev = "выручка без НДС" if comps["НДС"] else "выручка (НДС нет)"

    if obj == "Д":
        rate = rate_d / 100
        src = "льготная ставка региона" if mark_d else "обычная ставка"
        base_tax = inc * rate
        steps.append(("Налог УСН до уменьшения", f"{rev} {rub(inc)} × {pct(rate)} ({src})", base_tax))
        if form == "ИП":
            own = own_contrib_steps(steps, inc, rub(inc))
            comps["Взносы ИП за себя"] = own
            if staff > 0:
                reduce = min(own + sc, base_tax * 0.5)
                how = (f"взносы {rub(own)} + {rub(sc)} = {rub(own + sc)}; есть сотрудники, поэтому не больше "
                       f"50% налога: {rub(base_tax)} × 50% = {rub(base_tax * 0.5)}; берём меньшее")
            else:
                reduce = min(own, base_tax)
                how = f"взносы ИП {rub(own)}; сотрудников нет — можно уменьшить до нуля, но не больше налога {rub(base_tax)}"
        else:
            reduce = min(sc, base_tax * 0.5)
            how = (f"взносы за сотрудников {rub(sc)}, но не больше 50% налога: "
                   f"{rub(base_tax)} × 50% = {rub(base_tax * 0.5)}; берём меньшее")
        if reduce:
            steps.append(("Уменьшение налога на взносы", how, -reduce))
        comps["Налог"] = base_tax - reduce
        steps.append(("Налог УСН к уплате", f"{rub(base_tax)} − {rub(reduce)}", comps["Налог"]))
        regime = f"УСН «Доходы» {rate_d:g}%{mark_d}{title_vat}"
    else:
        rate = rate_dr / 100
        src = "льготная ставка региона" if mark_dr else "обычная ставка"
        own = 0.0
        if form == "ИП":
            diff = inc - exp - payroll - sc
            steps.append(("Разница для взноса 1%",
                          f"{rub(inc)} − {rub(exp)}" + (f" − {rub(payroll)} − {rub(sc)}" if payroll else ""), diff))
            own = own_contrib_steps(steps, diff, rub(diff))
            comps["Взносы ИП за себя"] = own
        base = inc - exp - payroll - sc - own
        how = f"{rev} {rub(inc)} − расходы {rub(exp)}"
        if payroll:
            how += f" − зарплата {rub(payroll)} − взносы за сотрудников {rub(sc)}"
        if own:
            how += f" − взносы ИП {rub(own)}"
        steps.append(("Налоговая база", how, base))
        tax = max(base, 0) * rate
        steps.append(("Налог по ставке", f"{rub(max(base, 0))} × {pct(rate)} ({src})", tax))
        min_tax = inc * 0.01
        steps.append(("Минимальный налог", f"{rub(inc)} × 1%", min_tax))
        comps["Налог"] = max(tax, min_tax)
        steps.append(("Налог УСН к уплате", "больший из двух: налог по ставке или минимальный", comps["Налог"]))
        regime = f"УСН «Д−Р» {rate_dr:g}%{mark_dr}{title_vat}"

    if form == "ООО":
        profit = inc - exp - payroll - sc - comps["Налог"]
        how = f"{rub(inc)} − {rub(exp)}" + (f" − {rub(payroll)} − {rub(sc)}" if payroll else "") + f" − налог {rub(comps['Налог'])}"
        comps["НДФЛ с дивидендов"] = dividend_steps(steps, profit, how)

    vat_loss_step(steps, p, vat_rate, comps)
    return result(form, regime, comps, steps, problems, p)


def calc_osno(p, form, food=False):
    if food:
        p = food_payroll(p)
    payroll = p["payroll"]
    comps = dict.fromkeys(COMPONENTS, 0.0)
    steps = []
    input_steps(steps, p)
    ex = food_exempt(p) if food else 0.0
    comps["НДС"], inc, exp = vat22_steps(steps, p, ex)
    sc = staff_steps(steps, p)
    comps["Взносы за сотрудников"] = sc
    profit = inc - exp - payroll - sc
    profit_how = f"{rub(inc)} − {rub(exp)}" + (f" − {rub(payroll)} − {rub(sc)}" if payroll else "")
    if form == "ИП":
        steps.append(("Прибыль (для взноса 1% и НДФЛ)", profit_how, profit))
        own = own_contrib_steps(steps, profit, rub(profit))
        comps["Взносы ИП за себя"] = own
        base = max(profit - own, 0)
        steps.append(("База НДФЛ", f"{rub(profit)} − взносы ИП {rub(own)}", base))
        comps["Налог"] = progressive(base, NDFL_SCALE)
        steps.append(("НДФЛ (прогрессивная шкала 13–22%)",
                      "шкала НДФЛ для ИП: 13% до 2 400 000 ₽, 15% от 2 400 000 до 5 000 000 ₽, "
                      "18% от 5 до 20 млн ₽, 20% от 20 до 50 млн ₽, 22% свыше 50 млн ₽. "
                      "Расчёт: " + progressive_how(base, NDFL_SCALE), comps["Налог"]))
    else:
        steps.append(("Прибыль", profit_how, profit))
        comps["Налог"] = max(profit, 0) * 0.25
        steps.append(("Налог на прибыль", f"{rub(max(profit, 0))} × 25%", comps["Налог"]))
        comps["НДФЛ с дивидендов"] = dividend_steps(
            steps, profit - comps["Налог"], f"{rub(profit)} − налог на прибыль {rub(comps['Налог'])}")
    vat_loss_step(steps, p, VAT * (1 - ex), comps)
    if food:
        return result(form, "ОСНО" + FOOD_TAG, comps, steps, list(p["food"]["problems"]), p)
    return result(form, "ОСНО", comps, steps, [], p)


def calc_ausn(p, form, obj):
    income, expenses, payroll, staff = p["income"], p["expenses"], p["payroll"], p["staff"]
    comps = dict.fromkeys(COMPONENTS, 0.0)
    problems = []
    if income > AUSN_LIMIT:
        problems.append(f"доход выше {rub(AUSN_LIMIT)}")
    if staff > AUSN_STAFF:
        problems.append(f"сотрудников больше {AUSN_STAFF}")
    steps = []
    input_steps(steps, p)
    steps.append(("НДС, взносы ИП и взносы за сотрудников", "на АУСН не платятся", 0.0))
    if obj == "Д":
        comps["Налог"] = income * 0.08
        steps.append(("Налог АУСН к уплате", f"выручка {rub(income)} × 8%", comps["Налог"]))
        regime = "АУСН «Доходы» 8%"
    else:
        base = income - expenses - payroll
        steps.append(("Налоговая база", f"выручка {rub(income)} − расходы {rub(expenses)}"
                                        + (f" − зарплата {rub(payroll)}" if payroll else ""), base))
        tax = max(base, 0) * 0.20
        steps.append(("Налог по ставке", f"{rub(max(base, 0))} × 20%", tax))
        min_tax = income * AUSN_MIN
        steps.append(("Минимальный налог", f"{rub(income)} × 3%", min_tax))
        comps["Налог"] = max(tax, min_tax)
        steps.append(("Налог АУСН к уплате", "больший из двух: налог по ставке или минимальный", comps["Налог"]))
        regime = "АУСН «Д−Р» 20%"
    if form == "ООО":
        profit = income - expenses - payroll - comps["Налог"]
        how = f"{rub(income)} − {rub(expenses)}" + (f" − {rub(payroll)}" if payroll else "") + f" − налог {rub(comps['Налог'])}"
        comps["НДФЛ с дивидендов"] = dividend_steps(steps, profit, how)
    vat_loss_step(steps, p, 0.0, comps)
    return result(form, regime, comps, steps, problems, p)


def psn_limit(year: int) -> int:
    return PSN_LIMITS[min(year, max(PSN_LIMITS))]


def psn_check(year: int, prev: float, cur: float, staff_psn: int):
    """Право на патент в году: (причины, месяц превышения лимита или None)."""
    limit = psn_limit(year)
    problems, month = [], None
    if prev > limit:
        problems.append(f"доход за {year - 1} год {rub(prev)} больше лимита ПСН на {year} год {rub(limit)} — "
                        "патент не выдадут")
    elif cur > limit:
        # выручка идёт равномерно по месяцам: ищем месяц, в котором итог с начала года превысит лимит
        month = int(limit * 12 // cur) + 1
        problems.append(f"доход {year} года {rub(cur)} больше лимита {rub(limit)}: превышение в {MONTHS_IN[month - 1]}, "
                        "право на патент теряется с начала его срока")
    if staff_psn > PSN_STAFF:
        problems.append(f"на патенте больше {PSN_STAFF} сотрудников")
    return problems, month


def psn_objects(p):
    """Если вся выручка на патенте, объект УСН не важен — один вариант."""
    return ("Д",) if p["psn"]["share"] >= 100 else ("Д", "ДР")


def calc_psn(p, obj, year=PSN_YEARS[0], prev=None):
    """ИП: патент на часть выручки, остальное — УСН (obj 'Д' или 'ДР')."""
    s = p["psn"]
    income, payroll, staff, pvd = p["income"], p["payroll"], p["staff"], s["pvd"]
    k = s["share"] / 100
    psn_inc, usn_inc = income * k, income * (1 - k)
    psn_staff = min(s["staff"], staff)
    usn_staff = staff - psn_staff
    comps = dict.fromkeys(COMPONENTS, 0.0)
    steps = []
    input_steps(steps, p)
    steps.append(("Выручка по патенту", f"{rub(income)} × {s['share']}% (поле «Доля выручки на патенте»)", psn_inc))
    if usn_inc:
        steps.append(("Выручка по УСН", f"{rub(income)} − {rub(psn_inc)}", usn_inc))
    problems, _ = psn_check(year, s["prev_income"] if prev is None else prev, income, psn_staff)

    # по патенту НДС нет; освобождение на УСН — по выручке обоих режимов
    vat_rate, title_vat = 0.0, ""
    if usn_inc and income > USN_VAT_FREE:
        vat_rate = 0.05 if income <= USN_VAT5_LIMIT else 0.07
        r = round(vat_rate * 100)
        comps["НДС"] = usn_inc * vat_rate / (1 + vat_rate)
        steps.append((f"НДС {r}% к уплате", f"выручка по УСН {rub(usn_inc)} × {r} ÷ {100 + r}: выручка обоих режимов "
                                            f"больше {rub(USN_VAT_FREE)}; по патенту НДС нет", comps["НДС"]))
        title_vat = f" + НДС {r}%"
    else:
        steps.append(("НДС", "не платится: по патенту НДС нет" + (
            f", на УСН — освобождение: выручка обоих режимов не больше {rub(USN_VAT_FREE)}" if usn_inc else ""), 0.0))
    usn_net = usn_inc - comps["НДС"]
    if usn_inc and income > USN_LIMIT:
        problems.append(f"доход выше лимита УСН {rub(USN_LIMIT)}")
    if usn_inc and staff > USN_STAFF:
        problems.append(f"сотрудников больше {USN_STAFF}")

    sc = staff_steps(steps, p)
    comps["Взносы за сотрудников"] = sc
    sc_psn = sc * psn_staff / staff if staff else 0.0
    sc_usn = sc - sc_psn
    if sc_psn and sc_usn:
        steps.append(("Из них взносы за сотрудников на патенте", f"{rub(sc)} × {psn_staff} из {staff} чел.", sc_psn))
    exp_usn = p["expenses"] * (1 - k)
    pay_usn = payroll * usn_staff / staff if staff else 0.0

    # взносы ИП: 1% с потенциального дохода по патенту плюс доход по УСН
    if not usn_inc:
        usn_base, usn_how = 0.0, ""
    elif obj == "Д":
        usn_base, usn_how = usn_net, f"доход по УСН {rub(usn_net)}"
    else:
        usn_base = max(usn_net - exp_usn - pay_usn - sc_usn, 0)
        usn_how = f"доходы минус расходы по УСН {rub(usn_base)}"
    base_1pct = usn_base + pvd
    steps.append(("База для взноса 1%", (usn_how + " + " if usn_how else "")
                  + f"потенциальный доход по патенту {rub(pvd)}", base_1pct))
    own = own_contrib_steps(steps, base_1pct, rub(base_1pct))
    comps["Взносы ИП за себя"] = own
    own_psn = own * k
    own_usn = own - own_psn
    if usn_inc:
        steps.append(("Взносы ИП за себя: доля патента",
                      f"{rub(own)} × {s['share']}% — делятся между режимами пропорционально выручке", own_psn))

    psn_tax = pvd * PSN_RATE
    steps.append(("Налог по патенту до уменьшения", f"потенциальный доход {rub(pvd)} × 6%", psn_tax))
    if psn_staff:
        red = min(own_psn + sc_psn, psn_tax * 0.5)
        how = (f"взносы {rub(own_psn)} + {rub(sc_psn)} = {rub(own_psn + sc_psn)}; на патенте есть сотрудники, "
               f"поэтому не больше 50% налога: {rub(psn_tax * 0.5)}; берём меньшее")
    else:
        red = min(own_psn, psn_tax)
        how = (f"взносы ИП {rub(own_psn)}; сотрудников на патенте нет — можно до нуля, "
               f"но не больше налога {rub(psn_tax)}")
    if red:
        steps.append(("Уменьшение патента на взносы", how, -red))
    comps["Патент"] = psn_tax - red
    steps.append(("Налог по патенту к уплате", f"{rub(psn_tax)} − {rub(red)}", comps["Патент"]))

    rate_d, mark_d, rate_dr, mark_dr = p["usn_rates"]["ИП"]
    if not usn_inc:
        regime = "ПСН (вся выручка на патенте)"
    elif obj == "Д":
        rate = rate_d / 100
        src = "льготная ставка региона" if mark_d else "обычная ставка"
        base_tax = usn_net * rate
        steps.append(("Налог УСН до уменьшения", f"выручка по УСН без НДС {rub(usn_net)} × {pct(rate)} ({src})", base_tax))
        if usn_staff:
            reduce = min(own_usn + sc_usn, base_tax * 0.5)
            how = (f"взносы {rub(own_usn)} + {rub(sc_usn)} = {rub(own_usn + sc_usn)}; на УСН есть сотрудники, "
                   f"поэтому не больше 50% налога: {rub(base_tax * 0.5)}; берём меньшее")
        else:
            reduce = min(own_usn, base_tax)
            how = f"доля взносов ИП на УСН {rub(own_usn)}, но не больше налога {rub(base_tax)}"
        if reduce:
            steps.append(("Уменьшение налога на взносы", how, -reduce))
        comps["Налог"] = base_tax - reduce
        steps.append(("Налог УСН к уплате", f"{rub(base_tax)} − {rub(reduce)}", comps["Налог"]))
        regime = f"ПСН + УСН «Доходы» {rate_d:g}%{mark_d}{title_vat}"
    else:
        rate = rate_dr / 100
        src = "льготная ставка региона" if mark_dr else "обычная ставка"
        base = usn_net - exp_usn - pay_usn - sc_usn - own_usn
        how = (f"выручка по УСН без НДС {rub(usn_net)} − расходы {rub(exp_usn)} "
               f"({100 - s['share']}% расходов — по доле выручки)")
        if pay_usn:
            how += f" − зарплата {rub(pay_usn)} − взносы за сотрудников {rub(sc_usn)}"
        how += f" − доля взносов ИП {rub(own_usn)}"
        steps.append(("Налоговая база УСН", how, base))
        tax = max(base, 0) * rate
        steps.append(("Налог по ставке", f"{rub(max(base, 0))} × {pct(rate)} ({src})", tax))
        min_tax = usn_net * 0.01
        steps.append(("Минимальный налог", f"{rub(usn_net)} × 1%", min_tax))
        comps["Налог"] = max(tax, min_tax)
        steps.append(("Налог УСН к уплате", "больший из двух: налог по ставке или минимальный", comps["Налог"]))
        regime = f"ПСН + УСН «Д−Р» {rate_dr:g}%{mark_dr}{title_vat}"

    vat_loss_step(steps, p, vat_rate * (1 - k), comps)
    return result("ИП", regime, comps, steps, problems, p)


def psn_forecast(p):
    """Патент на 2026–2028 годы: право, месяц превышения лимита, нагрузка с патентом и без."""
    s = p["psn"]
    g = s["growth"] / 100
    psn_staff = min(s["staff"], p["staff"])
    out = []
    for i, year in enumerate(PSN_YEARS):
        f = (1 + g) ** i
        py = dict(p, income=p["income"] * f, expenses=p["expenses"] * f, payroll=p["payroll"] * f,
                  input_vat=p["input_vat"] * f)
        prev = s["prev_income"] if i == 0 else p["income"] * (1 + g) ** (i - 1)
        problems, month = psn_check(year, prev, py["income"], psn_staff)
        modes = (None,) if py["income"] <= USN_VAT_FREE else ("reduced", "full")
        usn = [calc_usn(py, "ИП", o, m) for m in modes for o in ("Д", "ДР")]
        usn = [r for r in usn if r["Доступен"]]
        psn = [calc_psn(py, o, year, prev) for o in psn_objects(p)]
        out.append(dict(year=year, limit=psn_limit(year), prev=prev, income=py["income"], problems=problems,
                        month=month, usn=min(usn, key=lambda r: r["Итого"]) if usn else None,
                        psn=min(psn, key=lambda r: r["Итого"])))
    return out


def psn_verdict(years) -> tuple[str, str]:
    """Вывод по годам: (уровень сообщения, текст)."""
    ok = [y["year"] for y in years if not y["problems"]]
    bad = next((y for y in years if y["problems"]), None)
    if not bad:
        return "success", (f"Патент можно применять во всех годах: {', '.join(map(str, ok))}. "
                           f"С 2028 года лимит {rub(psn_limit(2028))} — следите, чтобы выручка его не превышала.")
    text = f"Патент можно применять: {', '.join(map(str, ok))} г. " if ok else ""
    if bad["month"]:
        text += (f"С патента клиент слетает в {bad['year']} году: в {MONTHS_IN[bad['month'] - 1]} выручка с начала "
                 f"года превысит лимит {rub(bad['limit'])}. Право теряется с начала срока патента — налог за весь "
                 "срок пересчитают по УСН, а уплаченный патент зачтут в налог УСН.")
    else:
        text += f"В {bad['year']} году патент не получить: " + "; ".join(bad["problems"]) + "."
    later = [str(y["year"]) for y in years if y["year"] > bad["year"] and y["problems"]]
    if later:
        text += f" В {', '.join(later)} г. патент тоже недоступен."
    return "error" if bad["year"] == PSN_YEARS[0] else "warning", text


def food_check(f):
    """Право на освобождение общепита по итогам прошлого года.
    Возвращает словарь: условия (название, значение, норма, выполнено), причины отказа, месяцы освобождения."""
    total, food, pay, staff, months, region = (f["prev_total"], f["prev_food"], f["pay"], f["staff"],
                                               f["pay_months"], f["region"])
    share = food / total * 100 if total else 0.0
    avg = pay / staff / months if staff and months else 0.0
    conds = [
        ("Доходы за прошлый год (все поступления)", rub(total), f"не больше {rub(FOOD_LIMIT)}", total <= FOOD_LIMIT),
        ("Доля доходов от услуг общепита", f"{rub(food)} ÷ {rub(total)} × 100 = {share:.2f}%".replace(".", ","),
         f"не меньше {FOOD_SHARE}%", share >= FOOD_SHARE),
        ("Среднемесячные выплаты работникам",
         (f"{rub(pay)} ÷ {staff:g} чел. ÷ {months} мес. = ".replace(".", ",", 1) + f"{avg:,.2f} ₽".replace(",", " ").replace(".", ","))
         if staff and months else "нет работников по трудовым договорам",
         f"не ниже средней по классу 56 в регионе: " + f"{region:,.2f} ₽".replace(",", " ").replace(".", ","),
         bool(staff and months and region and round(avg, 2) >= region)),
    ]
    shortfall = max(region * months * staff - pay, 0) if staff and months else 0.0
    out = dict(conds=conds, prev_share=share, avg=avg, problems=[], months=12, note="", shortfall=shortfall)
    if f["new"]:
        out["note"] = ("Организация создана (ИП зарегистрирован) в текущем году: условия о доходах, доле общепита "
                       "и зарплате в этом году не проверяются. В следующем году они проверяются по итогам этого.")
        return out
    if not conds[0][3]:
        out["problems"].append(f"доходы за прошлый год больше {rub(FOOD_LIMIT)}")
    if not conds[1][3]:
        out["problems"].append(f"доля общепита {share:.2f}% меньше {FOOD_SHARE}%".replace(".", ","))
    if not conds[2][3] and f["raise"] and region:
        name, value, norm, _ = conds[2]
        conds[2] = (name, value + " → план: поднять до средней по региону", norm, True)
        out["note"] = ("Сценарий «поднять зарплату»: условие о выплатах считается выполненным. Оно проверяется "
                       "по выплатам за весь прошлый год, поэтому зарплату нужно поднять уже в нём"
                       + (f": до конца года доплатить работникам ещё не меньше {rub(shortfall)} (премии по "
                          "трудовым договорам входят в выплаты по РСВ)" if shortfall else "")
                       + ". Средняя по региону за год публикуется в ЕМИСС только весной следующего года — "
                         "закладывайте запас. В вариантах с льготой ФОТ поднят до средней по региону, "
                         "взносы посчитаны с него.")
    elif not conds[2][3]:
        if not region:
            reason = "не указана средняя зарплата по классу 56 в регионе"
        elif not (staff and months):
            reason = "нет выплат работникам по трудовым договорам"
        else:
            reason = "среднемесячные выплаты работникам ниже средней по региону"
        soft_ok = CALC_YEAR == 2026 and f["soft"] and total <= FOOD_SOFT_LIMIT and conds[1][3]
        if soft_ok:
            out["months"] = FOOD_SOFT_MONTHS
            out["note"] = (f"Условие о зарплате не выполнено ({reason}), но действует послабление "
                           "Федерального закона от 25.04.2026 № 104-ФЗ: освобождение с 01.04.2026 по 31.12.2026 "
                           f"без этого условия (доход за 2025 год не больше {rub(FOOD_SOFT_LIMIT)}, освобождение "
                           "по ст. 145 на УСН или право на ПСН утрачено с 01.01.2026). За январь — март 2026 года "
                           "НДС с общепита платится. С 2027 года условие о зарплате снова обязательно.")
        else:
            out["problems"].append(reason)
    return out


def food_payroll(p):
    """Для вариантов с льготой: ФОТ, поднятый до средней зарплаты по классу 56 в регионе."""
    f = p["food"]
    need = f["region"] * 12 * p["staff"]
    if not f["raise"] or need <= p["payroll"]:
        return p
    return dict(p, payroll=need, raised_from=p["payroll"])


def food_exempt(p) -> float:
    """Доля годовой выручки, освобождённой от НДС как общепит (выручка — равномерно по месяцам)."""
    f = p["food"]
    return f["share"] / 100 * f["months"] / 12


def calc_all(p):
    rows = []
    for form in ("ИП", "ООО"):
        if vat_free(p):
            rows += [calc_usn(p, form, "Д", None), calc_usn(p, form, "ДР", None)]
        else:
            for mode in ("reduced", "full"):
                rows += [calc_usn(p, form, "Д", mode), calc_usn(p, form, "ДР", mode)]
                # при 100% общепита на весь год НДС не начисляется — вариант «22%» повторял бы «5%»
                all_free = p["food"] and p["food"]["share"] >= 100 and p["food"]["months"] == 12
                if p["food"] and not (all_free and mode == "full"):
                    rows += [calc_usn(p, form, "Д", mode, True), calc_usn(p, form, "ДР", mode, True)]
        rows.append(calc_osno(p, form))
        if p["food"]:
            rows.append(calc_osno(p, form, True))
        rows += [calc_ausn(p, form, "Д"), calc_ausn(p, form, "ДР")]
        if form == "ИП" and p["psn"]:
            rows += [calc_psn(p, o, CALC_YEAR) for o in psn_objects(p)]
    return rows


def warnings(p, best):
    w = []
    if p["staff"] > AUSN_STAFF or p["income"] > AUSN_LIMIT:
        w.append(("error", f"АУСН недоступна: нужно не больше {AUSN_STAFF} сотрудников и доход до {rub(AUSN_LIMIT)} в год."))
    else:
        w.append(("info", "АУСН действует не во всех регионах, требует зарплату только безналом и банк-партнёр. "
                          "Взносы «на травматизм» на АУСН платятся фиксированной суммой и в расчёт не включены."))
    if vat_prev(p) > USN_VAT_FREE:
        w.append(("warning", f"Доход за {CALC_YEAR - 1} год {rub(vat_prev(p))} выше {rub(USN_VAT_FREE)}: "
                             f"освобождения от НДС на УСН в {CALC_YEAR} году нет с 1 января (п. 1 ст. 145 НК)."))
    elif p["income"] > USN_VAT_FREE:
        w.append(("warning", f"Доход за {CALC_YEAR - 1} год не больше {rub(USN_VAT_FREE)}, поэтому с начала года "
                             f"НДС на УСН нет. Выручка этого года выше {rub(USN_VAT_FREE)}: освобождение пропадёт "
                             "с 1-го числа месяца после превышения. Годовой расчёт считает НДС на весь год — "
                             "точнее по месяцам во вкладке «По месяцам»."))
    if not vat_free(p):
        w.append(("warning", f"На УСН придётся платить НДС — "
                             f"5% (до {rub(USN_VAT5_LIMIT)}) или 7% без вычетов, либо 22% с вычетами. "
                             "Выбор пониженной ставки фиксируется на 3 года."))
    if p["income"] > USN_LIMIT:
        w.append(("error", f"Доход выше лимита УСН {rub(USN_LIMIT)} — доступна только ОСНО."))
    if p["staff"] > USN_STAFF:
        w.append(("error", f"Больше {USN_STAFF} сотрудников — УСН недоступна."))
    if p["staff"] and p["payroll"] / p["staff"] < MROT * 12:
        w.append(("warning", f"Средняя зарплата ниже МРОТ ({rub(MROT)} в месяц) — проверьте зарплату сотрудников."))
    if p["payroll"] and not p["staff"]:
        w.append(("warning", "Указана зарплата, но число сотрудников 0 — взносы с зарплаты не посчитаны."))
    if p["expenses"] + p["payroll"] > p["income"]:
        w.append(("warning", "Расходы с зарплатой больше выручки — бизнес в убытке, на УСН «Д−Р» платится минимальный налог."))
    if p["clients_vat"] and best is not None and best["НДС"] == 0:
        w.append(("warning", "Клиентам важен входящий НДС, а самый выгодный режим работает без НДС. "
                             "Проверьте, готовы ли клиенты работать без вычета при заданной скидке."))
    if p["psn"]:
        s = p["psn"]
        if s["staff"] > p["staff"]:
            w.append(("warning", f"Сотрудников на патенте указано {s['staff']}, а всего {p['staff']} — "
                                 f"в расчёте взято {p['staff']}."))
        if not s["pvd"]:
            w.append(("warning", "Не указан потенциальный доход по патенту — налог по патенту посчитан нулевым."))
        w.append(("info", "Патент — только для ИП и только по видам деятельности из закона субъекта. "
                          "Опт, поставка, продажа через маркетплейсы на патент не переводятся. "
                          f"Лимит выручки по УСН и патенту вместе: {rub(PSN_LIMITS[2026])} в 2026 году, "
                          f"{rub(PSN_LIMITS[2027])} в 2027 году, {rub(PSN_LIMITS[2028])} с 2028 года — "
                          "и за прошлый год, и с начала текущего."))
    if p["food"]:
        f = p["food"]
        if f["problems"]:
            w.append(("error", "Освобождение общепита от НДС недоступно: " + "; ".join(f["problems"]) + "."))
        else:
            w.append(("info", "Освобождение общепита по подп. 38 п. 3 ст. 149 НК обязательно, если условия выполнены. "
                              "Варианты без пометки «льгота общепита» — это расчёт при отказе от освобождения: "
                              "заявление в инспекцию не позднее 1-го числа квартала, с которого применяется отказ, "
                              "срок не меньше года, отказ — по всем услугам общепита (п. 5 ст. 149 НК)."))
        if f["note"]:
            w.append(("warning", f["note"]))
        w.append(("info", "Освобождение действует только на услуги общественного питания. Остальная выручка "
                          "(поле «Доля выручки от общепита в этом году») облагается НДС как обычно. При облагаемых "
                          "и освобождённых "
                          "операциях нужен раздельный учёт входного НДС (п. 4 ст. 149, п. 4 ст. 170 НК); "
                          "на УСН со ставкой 5 или 7% раздельный учёт не ведётся."))
        if vat_free(p):
            w.append(("info", f"Выручка не больше {rub(USN_VAT_FREE)}: на УСН НДС и так не платится по ст. 145 НК, "
                              "льгота общепита влияет только на вариант ОСНО."))
    return w


# ---------------------------------------------------------------------------
# Названия и цвета частей налоговой нагрузки, выгрузка в Excel
# ---------------------------------------------------------------------------
CHART_NAMES = {
    "Налог": "Налог по системе",
    "Патент": "Налог по патенту",
    "НДС": "НДС к уплате",
    "Взносы ИП за себя": "Взносы ИП за себя",
    "Взносы за сотрудников": "Взносы за сотрудников",
    "НДФЛ с дивидендов": "НДФЛ с дивидендов",
    "Потери без НДС": "Скидка клиентам без НДС",
    "Доплата зарплаты": "Доплата зарплаты для льготы",
}
CHART_COLORS = {
    "Налог": "#FF8A00",
    "Патент": "#E0B300",
    "НДС": "#0A6CFF",
    "Взносы ИП за себя": "#9B6BC4",
    "Взносы за сотрудников": "#12A33A",
    "НДФЛ с дивидендов": "#D9534F",
    "Потери без НДС": "#9E9E9E",
    "Доплата зарплаты": "#7A4E2D",
}
XLSX_COLUMNS = [
    ("Название", "Вариант"),
    ("Налог", "Налог по системе (УСН / НДФЛ / на прибыль), ₽"),
    ("Патент", "Налог по патенту, ₽"),
    ("НДС", "НДС к уплате, ₽"),
    ("Взносы ИП за себя", "Взносы ИП за себя, ₽"),
    ("Взносы за сотрудников", "Взносы за сотрудников, ₽"),
    ("НДФЛ с дивидендов", "НДФЛ с дивидендов собственника ООО, ₽"),
    ("Потери без НДС", "Скидка клиентам за работу без НДС, ₽"),
    ("Доплата зарплаты", "Доплата зарплаты до средней по региону (льгота общепита), ₽"),
    ("Итого", "Налоговая нагрузка, ₽"),
    ("% от дохода", "Налоговая нагрузка, % от выручки"),
    ("Прибыль до налогов", "Прибыль до налогов, ₽"),
    ("Чистая прибыль", "Чистая прибыль после налогов, ₽"),
    ("Собственнику", "Чистая прибыль собственнику ООО (после НДФЛ с дивидендов), ₽"),
    ("Зарплата", "Зарплата сотрудников, ₽"),
    ("Зарплата со взносами", "Зарплата вместе со взносами, ₽"),
    ("Статус", "Доступен ли"),
]


PART_STEPS = ("к уплате", "Взносы ИП за себя, всего", "Взносы за сотрудников", "НДФЛ с дивидендов",
              "НДФЛ (прогрессивная", "Налог на прибыль", "Скидка клиентам",
              "Доплата зарплаты")
TOTAL_STEPS = ("Налоговая нагрузка", "Чистая прибыль после", "Чистая прибыль собственнику")


def is_part_step(name: str) -> bool:
    """Шаг, сумма которого входит в налоговую нагрузку."""
    return any(k in name for k in PART_STEPS) and not name.startswith("НДС начисленный")


def is_total_step(name: str) -> bool:
    return name.startswith(TOTAL_STEPS)


def fmt_value(value) -> str:
    if isinstance(value, str):
        return value
    return f"{value:,.2f} ₽".replace(",", " ").replace(".", ",")


def steps_html(steps) -> str:
    """Таблица «что считаем — как считаем — сумма» для вкладки «Подробный расчёт»."""
    from html import escape
    rows = []
    for name, how, value in steps:
        style = ""
        if is_part_step(name):
            style = "background:#E6F8CF;"
        if is_total_step(name):
            style += "font-weight:700;background:#C9F29B;"
        rows.append(f'<tr style="{style}"><td>{escape(name)}</td><td>{escape(how)}</td>'
                    f'<td class="num">{escape(fmt_value(value))}</td></tr>')
    return ('<style>.steps-table{border-collapse:collapse;width:100%;font-size:14px}'
            '.steps-table th,.steps-table td{border:1px solid #DCE8CF;padding:6px 10px;vertical-align:top;text-align:left}'
            '.steps-table th{background:#E6F8CF}.steps-table td.num{text-align:right;white-space:nowrap}</style>'
            '<div style="overflow-x:auto"><table class="steps-table"><tr><th>Что считаем</th>'
            '<th>Откуда берём и как считаем</th><th>Сумма</th></tr>' + "".join(rows) + "</table></div>")


PARAMS_SHEET = "_параметры"


def build_xlsx(p, rows, best, years=None) -> bytes:
    """Файл Excel: исходные данные, сравнение вариантов, расчёт по шагам, патент по годам."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    # обычный числовой формат без «₽»: ячейки можно складывать формулами, суммы — с копейками
    money, pct = '#,##0.00', '0.0%'
    bold = Font(bold=True)
    head_fill = PatternFill("solid", fgColor="FFF5EC")
    best_fill = PatternFill("solid", fgColor="C9F29B")
    grey = Font(color="999999")
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="top")

    wb = Workbook()

    # Лист 1. Исходные данные
    ws = wb.active
    ws.title = "Исходные данные"
    ws.append([f"Расчёт налоговой нагрузки на {CALC_YEAR} год"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    rate_d, mark_d, rate_dr, mark_dr = p["usn_rates"]["ИП"]
    data = [
        ("Выручка за год (с НДС)", p["income"], money),
        ("Расходы за год", p["expenses"], money),
        ("Входящий НДС к вычету (уже входит в расходы)", p["input_vat"], money),
        (f"Доход за {CALC_YEAR - 1} год — для освобождения от НДС на УСН", vat_prev(p), money),
        ("Количество сотрудников", p["staff"], "0"),
        ("Зарплата сотрудников за год (начислено)", p["payroll"], money),
        ("Прибыль до налогов (выручка − расходы − зарплата)", p["income"] - p["expenses"] - p["payroll"], money),
        ("Ставка УСН «Доходы», %", rate_d, "0.0"),
        ("Ставка УСН «Доходы минус расходы», %", rate_dr, "0.0"),
        ("Льготный тариф взносов МСП", "да" if p["msp"] else "нет", None),
        ("Клиентам важен входящий НДС", "да" if p["clients_vat"] else "нет", None),
    ]
    if p["clients_vat"]:
        data.append(("Скидка клиентам без НДС, %", p["vat_discount"], "0"))
    if p["psn"]:
        s = p["psn"]
        data += [
            ("Потенциальный доход по патенту за год", s["pvd"], money),
            ("Доля выручки на патенте, %", s["share"], "0"),
            ("Сотрудников на патенте", s["staff"], "0"),
            (f"Выручка за {PSN_YEARS[0] - 1} год (УСН и патент)", s["prev_income"], money),
            ("Рост выручки в следующие годы, % в год", s["growth"], "0"),
        ]
    if p["food"]:
        f = p["food"]
        data += [
            ("Общепит: доля выручки от общепита в этом году, %", f["share"], "0"),
            ("Общепит: создан в текущем году", "да" if f["new"] else "нет", None),
            ("Общепит: доходы за прошлый год (все поступления)", f["prev_total"], money),
            ("Общепит: из них от услуг общепита", f["prev_food"], money),
            ("Общепит: выплаты работникам за прошлый год по РСВ", f["pay"], money),
            ("Общепит: среднесписочная численность", f["staff"], "0"),
            ("Общепит: месяцев с начислениями", f["pay_months"], "0"),
            ("Общепит: средняя зарплата по классу 56 в регионе", f["region"], money),
            ("Общепит: освобождение по ст. 145 или ПСН утрачены с 01.01.2026", "да" if f["soft"] else "нет", None),
            ("Общепит: сценарий «поднять зарплату до средней по региону»", "да" if f["raise"] else "нет", None),
        ]
    for name, value, fmt in data:
        ws.append([name + (", ₽" if fmt == money else ""), round(value, 2) if isinstance(value, float) else value])
        if fmt:
            ws.cell(ws.max_row, 2).number_format = fmt
    if best:
        ws.append([])
        ws.append(["Самый выгодный вариант", best["Название"]])
        ws.append(["Налоговая нагрузка, ₽", round(best["Итого"], 2)])
        ws.cell(ws.max_row, 2).number_format = money
        ws.append(["Чистая прибыль после налогов, ₽", round(best["Собственнику"], 2)])
        ws.cell(ws.max_row, 2).number_format = money
        for r in range(ws.max_row - 2, ws.max_row + 1):
            ws.cell(r, 1).font = bold
            ws.cell(r, 2).font = bold
    ws.append([])
    ws.append(["Расчёт ориентировочный. Итоговое решение принимает бухгалтер с учётом всех обстоятельств."])
    ws.column_dimensions["A"].width = 52
    ws.column_dimensions["B"].width = 22

    # Лист 2. Сравнение
    ws = wb.create_sheet("Сравнение")
    ordered = sorted(rows, key=lambda r: (not r["Доступен"], r["Итого"]))
    cols = [(k, h) for k, h in XLSX_COLUMNS
            if k not in OPTIONAL + tuple(SALARY_COLS) or any(r[k] for r in rows)]
    ws.append([h for _, h in cols])
    for c in range(1, len(cols) + 1):
        cell = ws.cell(1, c)
        cell.font, cell.fill, cell.alignment, cell.border = bold, head_fill, wrap, border
    ws.row_dimensions[1].height = 60
    for r in ordered:
        line = []
        for k, _ in cols:
            if k == "% от дохода":
                line.append(r[k] / 100)
            elif k == "Статус":
                line.append("доступен" if r["Доступен"] else "недоступен: " + "; ".join(r["Причины"]))
            elif k == "Собственнику" and r["Форма"] != "ООО":
                line.append("—")
            else:
                line.append(round(r[k], 2) if isinstance(r[k], float) else r[k])
        ws.append(line)
        row = ws.max_row
        for c, (k, _) in enumerate(cols, start=1):
            cell = ws.cell(row, c)
            cell.border = border
            if k == "% от дохода":
                cell.number_format = pct
            elif k not in ("Название", "Статус"):
                cell.number_format = money
            if best and r["Название"] == best["Название"]:
                cell.fill, cell.font = best_fill, bold
            elif not r["Доступен"]:
                cell.font = grey
    ws.column_dimensions["A"].width = 42
    for c in range(2, len(cols) + 1):
        ws.column_dimensions[get_column_letter(c)].width = 18
    ws.column_dimensions[get_column_letter(len(cols))].width = 30
    ws.freeze_panes = "B2"
    ws.append([])
    ws.append(["Зелёным выделен самый выгодный вариант, серым — недоступные."])

    # Лист 3. Расчёт по шагам
    ws = wb.create_sheet("Из чего сложилась сумма")
    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 90
    ws.column_dimensions["C"].width = 18
    part_fill = PatternFill("solid", fgColor="E6F8CF")
    for r in ordered:
        ws.append([r["Название"] + ("" if r["Доступен"] else " — недоступен: " + "; ".join(r["Причины"]))])
        ws.cell(ws.max_row, 1).font = Font(bold=True, size=12)
        if best and r["Название"] == best["Название"]:
            ws.cell(ws.max_row, 1).fill = best_fill
        ws.append(["Что считаем", "Откуда берём и как считаем", "Сумма, ₽"])
        for c in range(1, 4):
            ws.cell(ws.max_row, c).font, ws.cell(ws.max_row, c).fill = bold, head_fill
        for name, how, value in r["Шаги"]:
            if isinstance(value, str) and value.endswith("%"):
                ws.append([name, how, round(r["% от дохода"] / 100, 4)])
                ws.cell(ws.max_row, 3).number_format = pct
            else:
                ws.append([name, how, round(value, 2) if isinstance(value, float) else value])
                if isinstance(value, (int, float)):
                    ws.cell(ws.max_row, 3).number_format = money
            row = ws.max_row
            ws.cell(row, 2).alignment = wrap
            for c in range(1, 4):
                ws.cell(row, c).border = border
                if is_part_step(name):
                    ws.cell(row, c).fill = part_fill
                if is_total_step(name):
                    ws.cell(row, c).font = bold
        ws.append([])
    ws.append(["Салатовым выделены суммы, которые входят в налоговую нагрузку."])

    # Лист 4. Патент по годам
    if years:
        ws = wb.create_sheet("Патент по годам")
        ws.append(["Год", "Лимит ПСН, ₽", "Выручка прошлого года, ₽", "Выручка года, ₽", "Патент",
                   "Нагрузка с патентом, ₽", "Лучший вариант с патентом", "Нагрузка на УСН без патента, ₽",
                   "Лучший вариант без патента", "Экономия от патента, ₽"])
        for c in range(1, 11):
            cell = ws.cell(1, c)
            cell.font, cell.fill, cell.alignment, cell.border = bold, head_fill, wrap, border
        ws.row_dimensions[1].height = 45
        for y in years:
            usn = y["usn"]["Итого"] if y["usn"] else None
            psn = None if y["problems"] else y["psn"]["Итого"]
            ws.append([y["year"], y["limit"], round(y["prev"], 2), round(y["income"], 2),
                       "можно" if not y["problems"] else "нельзя: " + "; ".join(y["problems"]),
                       round(psn, 2) if psn is not None else "—",
                       y["psn"]["Режим"] if psn is not None else "—",
                       round(usn, 2) if usn is not None else "—",
                       y["usn"]["Режим"] if y["usn"] else "—",
                       round(usn - psn, 2) if usn is not None and psn is not None else "—"])
            row = ws.max_row
            for c in range(1, 11):
                ws.cell(row, c).border = border
                ws.cell(row, c).alignment = wrap
                if c in (2, 3, 4, 6, 8, 10):
                    ws.cell(row, c).number_format = money
        for c, w in enumerate((8, 16, 18, 18, 50, 18, 34, 18, 34, 18), start=1):
            ws.column_dimensions[get_column_letter(c)].width = w
        ws.append([])
        ws.append([psn_verdict(years)[1]])
        ws.append(["Прогноз: выручка, расходы и ФОТ растут на заданный процент в год; потенциальный доход "
                   "по патенту и ставки взносов — как в 2026 году."])

    # Лист 5. Общепит
    if p["food"]:
        f = p["food"]
        ws = wb.create_sheet("Общепит")
        ws.append(["Освобождение общепита от НДС (подп. 38 п. 3 ст. 149 НК): условия по итогам прошлого года"])
        ws["A1"].font = Font(bold=True, size=12)
        ws.append([])
        ws.append(["Условие", "Расчёт", "Норма", "Выполнено"])
        for c in range(1, 5):
            ws.cell(ws.max_row, c).font, ws.cell(ws.max_row, c).fill = bold, head_fill
        for name, value, norm, ok in f["conds"]:
            ws.append([name, value, norm, "да" if ok else "нет"])
            for c in range(1, 5):
                ws.cell(ws.max_row, c).border = border
                ws.cell(ws.max_row, c).alignment = wrap
        ws.append([])
        if f["problems"]:
            verdict = "Освобождения нет: " + "; ".join(f["problems"]) + "."
        elif f["months"] < 12:
            verdict = f"Освобождение есть на {f['months']} месяцев (апрель — декабрь 2026 года)."
        else:
            verdict = "Освобождение есть на весь год."
        ws.append([verdict])
        ws.cell(ws.max_row, 1).font = bold
        if f["note"]:
            ws.append([f["note"]])
        food_rows = [r for r in rows if FOOD_TAG in r["Режим"] and r["Доступен"]]
        plain = [r for r in rows if FOOD_TAG not in r["Режим"] and r["Доступен"] and "ПСН" not in r["Режим"]
                 and "АУСН" not in r["Режим"]]
        if food_rows and plain:
            bf, bp = min(food_rows, key=lambda r: r["Итого"]), min(plain, key=lambda r: r["Итого"])
            ws.append([])
            for label, r in (("Лучший вариант с льготой", bf), ("Лучший вариант без льготы (отказ)", bp)):
                ws.append([label, r["Название"], round(r["Итого"], 2)])
                ws.cell(ws.max_row, 3).number_format = money
            ws.append(["Выгода от льготы с учётом доплаты зарплаты", "", round(bp["Итого"] - bf["Итого"], 2)])
            ws.cell(ws.max_row, 3).number_format = money
            ws.cell(ws.max_row, 1).font = ws.cell(ws.max_row, 3).font = bold
        for c, w in enumerate((44, 60, 40, 12), start=1):
            ws.column_dimensions[get_column_letter(c)].width = w

    # Скрытый лист: из него калькулятор восстанавливает расчёт («Открыть сохранённый расчёт»)
    ws = wb.create_sheet(PARAMS_SHEET)
    for k, v in p["saved"].items():
        ws.append([k, encode(v)])
    ws.sheet_state = "hidden"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def load_xlsx(file) -> dict:
    """Значения полей из файла, скачанного калькулятором; пустой словарь, если листа нет."""
    from openpyxl import load_workbook

    try:
        wb = load_workbook(file, read_only=True)
    except Exception:
        return {}
    if PARAMS_SHEET not in wb.sheetnames:
        return {}
    return {k: decode(k, v) for k, v in wb[PARAMS_SHEET].iter_rows(values_only=True) if k in DEFAULTS}


# ---------------------------------------------------------------------------
# Помесячный расчёт: одна система, выручка / расходы / зарплата по месяцам.
# Налог считается нарастающим итогом с начала года, как его считает закон: УСН — авансы за квартал,
# полугодие, 9 месяцев и налог за год; АУСН — каждый месяц. Минимальный налог — только по итогам года.
# Те же формулы пишутся в Excel, чтобы там можно было менять цифры по месяцам.
# ---------------------------------------------------------------------------
MONTH_NAMES = ["Январь", "Февраль", "Март", "Апрель", "Май", "Июнь", "Июль", "Август", "Сентябрь",
               "Октябрь", "Ноябрь", "Декабрь"]
MONTHLY_REGIMES = {
    "УСН «Доходы»": "УСН Д",
    "УСН «Доходы минус расходы»": "УСН ДР",
    "АУСН «Доходы» 8%": "АУСН Д",
    "АУСН «Доходы минус расходы» 20%": "АУСН ДР",
}
MONTHLY_COLS = [  # ключ, заголовок
    ("Выручка", "Выручка (с НДС, если он есть)"), ("Расходы", "Расходы"), ("Зарплата", "Зарплата"),
    ("Общепит", "из неё общепит — освобождена от НДС"), ("НДС", "НДС к уплате"), ("Доход", "Доход для налога"),
    ("Доход нараст", "Доход с начала года"), ("Взносы сотр", "Взносы за сотрудников"),
    ("Взносы ИП фикс", "Взносы ИП фиксированные"), ("1% нараст", "Взносы ИП 1% с начала года"),
    ("База нараст", "Налоговая база с начала года"), ("Налог по ставке нараст", "Налог по ставке с начала года"),
    ("Уменьшение нараст", "Уменьшение на взносы с начала года"), ("Перенос", "Перенесено в расходы: убыток и разница с минимальным налогом прошлых месяцев"),
    ("Мин налог", "Минимальный налог 1% за год — только для сравнения в декабре"),
    ("Налог нараст", "Налог к уплате с начала года"), ("Налог за месяц", "Налог за месяц"),
    ("Нагрузка", "Налоговая нагрузка за месяц"), ("Прибыль", "Прибыль до налогов"),
    ("Чистая", "Чистая прибыль после налогов"), ("Платёж", "Платёж налога в бюджет"),
]
# суммы за год — сложением месяцев; «нарастающие» — значение декабря
MONTHLY_SUM = ("Выручка", "Расходы", "Зарплата", "Общепит", "НДС", "Доход", "Взносы сотр", "Взносы ИП фикс",
               "Налог за месяц", "Нагрузка", "Прибыль", "Чистая", "Платёж")


def monthly_params(regime, form, usn_rate, vat, share, start, staff, msp) -> dict:
    code = MONTHLY_REGIMES[regime]
    rate = {"УСН Д": usn_rate[0], "УСН ДР": usn_rate[1], "АУСН Д": 8.0, "АУСН ДР": 20.0}[code]
    ausn = code.startswith("АУСН")
    return dict(regime=regime, code=code, form=form, rate=rate, ausn=ausn,
                vat=0.0 if ausn else float(vat), share=0.0 if ausn else float(share), start=int(start),
                staff=int(staff), msp=bool(msp), fixed=IP_FIXED if form == "ИП" and not ausn else 0.0,
                thr=IP_1PCT_THRESHOLD, cap=IP_1PCT_CAP, base=INS_BASE, mrot=MROT, injury=INJURY * 100,
                min_rate={"УСН ДР": 1.0, "АУСН ДР": 3.0}.get(code, 0.0), year=CALC_YEAR)


def monthly_calc(m: dict, months: list) -> list:
    """months — 12 словарей {Выручка, Расходы, Зарплата}. Возвращает 12 строк расчёта (как формулы в Excel)."""
    out, c = [], dict(inc=0.0, exp=0.0, pay=0.0, sc=0.0, fix=0.0)
    prev_k = prev_tax = carry = 0.0
    ip_usn = m["form"] == "ИП" and not m["ausn"]
    ausn_dr = m["code"] == "АУСН ДР"  # налоговый период — месяц, минимальный налог сравнивается каждый месяц
    for i, mo in enumerate(months, start=1):
        b, e, d = float(mo["Выручка"] or 0), float(mo["Расходы"] or 0), float(mo["Зарплата"] or 0)
        food = 0.0 if m["ausn"] else b * (m["share"] / 100 if i >= m["start"] else 0)
        vat = (b - food) * m["vat"] / (100 + m["vat"])
        inc = b - vat
        sc = 0.0
        if m["staff"] and not m["ausn"]:
            per = d / m["staff"]
            if m["msp"]:
                main = min(per, 1.5 * m["mrot"]) * 0.30 + max(per - 1.5 * m["mrot"], 0) * 0.15
            else:
                room = max(m["base"] - c["pay"] / m["staff"], 0)
                main = min(per, room) * 0.30 + max(per - room, 0) * 0.151
            sc = m["staff"] * (main + per * m["injury"] / 100)
        fix = m["fixed"] / 12 if ip_usn else 0.0
        c["inc"] += inc; c["exp"] += e; c["pay"] += d; c["sc"] += sc; c["fix"] += fix
        if ip_usn:
            b1 = c["inc"] if m["code"] == "УСН Д" else c["inc"] - c["exp"] - c["pay"] - c["sc"]
            k = min(max(b1 - m["thr"], 0) * 0.01, m["cap"])
        else:
            k = 0.0
        carry_in = carry
        if ausn_dr:
            base = inc - e - d - carry_in
        elif m["code"] in ("УСН Д", "АУСН Д"):
            base = c["inc"]
        else:
            base = c["inc"] - c["exp"] - c["pay"] - c["sc"] - c["fix"] - k
        by_rate = max(base, 0) * m["rate"] / 100
        if m["code"] == "УСН Д":
            contrib = c["sc"] + c["fix"] + k
            reduce = min(contrib, by_rate * 0.5) if m["staff"] else min(contrib, by_rate)
        else:
            reduce = 0.0
        if ausn_dr:  # ч. 3–7 ст. 9 Закона 17-ФЗ
            min_tax = inc * m["min_rate"] / 100
            tax = prev_tax + max(by_rate, min_tax)
            carry = max(-base, 0) + max(min_tax - by_rate, 0)
        else:
            min_tax = c["inc"] * m["min_rate"] / 100 if i == 12 else 0.0
            tax = max(by_rate - reduce, min_tax)
        month_tax = tax - prev_tax
        load = month_tax + vat + sc + fix + (k - prev_k)
        out.append({"Месяц": MONTH_NAMES[i - 1], "Выручка": b, "Расходы": e, "Зарплата": d, "Общепит": food,
                    "НДС": vat, "Доход": inc, "Доход нараст": c["inc"], "Взносы сотр": sc, "Взносы ИП фикс": fix,
                    "1% нараст": k, "База нараст": base, "Налог по ставке нараст": by_rate,
                    "Уменьшение нараст": reduce, "Перенос": carry_in, "Мин налог": min_tax, "Налог нараст": tax,
                    "Налог за месяц": month_tax, "Нагрузка": load, "Прибыль": b - e - d, "Чистая": b - e - d - load,
                    "Платёж": 0.0})
        prev_k, prev_tax = k, tax
    for i, r in enumerate(out, start=1):  # УСН платится раз в квартал, АУСН — каждый месяц
        if m["ausn"]:
            r["Платёж"] = r["Налог за месяц"]
        elif i % 3 == 0:
            r["Платёж"] = sum(x["Налог за месяц"] for x in out[i - 3:i])
    return out


MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября", "октября",
              "ноября", "декабря"]


def monthly_payments(m: dict) -> list:
    """Платёжный календарь: что, до какого числа и из каких строк расчёта по месяцам.
    Каждый платёж: {date: (год, месяц, день), what, refs: [(ключ, № месяца)], factor}."""
    y, out = m["year"], []

    def add(date, what, refs, factor=1.0):
        out.append(dict(date=date, what=what, refs=refs, factor=factor))

    def nxt(i):  # месяц после i-го: (год, месяц)
        return (y + 1, 1) if i == 12 else (y, i + 1)
    if m["ausn"]:
        for i in range(1, 13):
            yy, mm = nxt(i)
            add((yy, mm, 25), f"Налог АУСН за {MONTH_NAMES[i - 1].lower()}", [("Налог за месяц", i)])
        return sorted(out, key=lambda p: p["date"])
    for q in range(1, 5):
        months = [3 * q - 2, 3 * q - 1, 3 * q]
        if m["vat"]:
            for k in range(3):  # НДС за квартал — тремя равными частями в следующие три месяца
                mm = 3 * q + 1 + k
                add((y + (mm > 12), (mm - 1) % 12 + 1, 28), f"НДС за {q} квартал, {k + 1}/3",
                    [("НДС", i) for i in months], 1 / 3)
        if q < 4:
            add((y, 3 * q + 1, 28), f"Аванс УСН за {['I квартал', 'полугодие', '9 месяцев'][q - 1]}",
                [("Платёж", 3 * q)])
        else:
            add((y + 1, 4 if m["form"] == "ИП" else 3, 28), "Налог УСН за год (доплата)", [("Платёж", 12)])
    if m["staff"]:
        for i in range(1, 13):
            yy, mm = nxt(i)
            add((yy, mm, 28), f"Взносы за сотрудников за {MONTH_NAMES[i - 1].lower()}", [("Взносы сотр", i)])
    if m["form"] == "ИП":
        add((y, 12, 28), "Взносы ИП за себя фиксированные (можно частями в течение года)",
            [("Взносы ИП фикс", i) for i in range(1, 13)])
        add((y + 1, 7, 1), "Взносы ИП за себя 1% с дохода свыше 300 000 ₽", [("1% нараст", 12)])
    return sorted(out, key=lambda p: p["date"])


def monthly_names(code: str) -> dict:
    """Заголовки колонок под систему: на Д−Р взносы — расход, на АУСН Д−Р всё считается за месяц."""
    names = dict(MONTHLY_COLS)
    if code == "УСН ДР":
        names["1% нараст"] = "Взносы ИП 1% с начала года — расход, уменьшает базу"
        names["База нараст"] = "Налоговая база с начала года: доход − расходы − зарплата − все взносы"
    elif code == "АУСН ДР":
        names["База нараст"] = "Налоговая база за месяц: доход − расходы − зарплата − перенесённое"
        names["Налог по ставке нараст"] = "Налог 20% за месяц"
        names["Мин налог"] = "Минимальный налог 3% от дохода месяца — платится, если больше налога 20%"
    elif code == "УСН Д":
        names["1% нараст"] = "Взносы ИП 1% с начала года — уменьшают налог"
    return names


def monthly_total(rows: list, m: dict = None) -> dict:
    t = {"Месяц": "Итого за год"}
    extra = ("База нараст", "Налог по ставке нараст", "Мин налог") if m and m["code"] == "АУСН ДР" else ()
    for k, _ in MONTHLY_COLS:
        t[k] = sum(r[k] for r in rows) if k in MONTHLY_SUM or k in extra else rows[-1][k]
    return t


def monthly_xlsx(m: dict, rows: list) -> bytes:
    """Excel с формулами: жёлтые ячейки (выручка, расходы, зарплата по месяцам, параметры) можно менять."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "По месяцам"
    money = '#,##0.00'
    bold = Font(bold=True)
    inp = PatternFill("solid", fgColor="FFF2B3")
    head = PatternFill("solid", fgColor="E6F8CF")
    tot = PatternFill("solid", fgColor="C9F29B")
    thin = Side(style="thin", color="D0D0D0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="top")

    ws["A1"] = f"{m['form']} · {m['regime']} — расчёт по месяцам, {m['year']} год"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = ("Жёлтые ячейки можно менять: выручку, расходы и зарплату по месяцам и параметры. Остальное "
                "пересчитается само. Налог считается нарастающим итогом с начала года, как в декларации.")
    params = [  # строка, подпись, значение, формат
        ("Система (не менять — формулы под неё)", m["code"], None),
        ("Форма: ИП или ООО", m["form"], None),
        ("Ставка налога, %", m["rate"], "0.0"),
        ("Ставка НДС на УСН, % (0 — освобождение по ст. 145)", m["vat"], "0"),
        ("Доля выручки от общепита (освобождена от НДС), %", m["share"], "0"),
        ("Освобождение общепита действует с месяца №", m["start"], "0"),
        ("Количество сотрудников", m["staff"], "0"),
        ("Тариф взносов МСП: 1 — да, 0 — нет", 1 if m["msp"] else 0, "0"),
        ("Взносы ИП фиксированные за год", m["fixed"], money),
        ("Взносы ИП 1%: с дохода свыше", m["thr"], money),
        ("Взносы ИП 1%: не больше", m["cap"], money),
        ("Предельная база взносов на сотрудника за год", m["base"], money),
        ("МРОТ в месяц", m["mrot"], money),
        ("Взносы «на травматизм», %", m["injury"], "0.0"),
        ("Минимальный налог, % от дохода (УСН — за год, АУСН — за месяц)", m["min_rate"], "0.0"),
    ]
    P = {}
    for n, (label, value, fmt) in enumerate(params, start=4):
        ws.cell(n, 1, label)
        cell = ws.cell(n, 2, value)
        cell.fill, cell.border = inp, border
        if fmt:
            cell.number_format = fmt
        P[n - 4] = f"$B${n}"
    (SYS, FORM, RATE, VAT, SHARE, START, STAFF, MSP, FIX, THR, CAP, BASE, MROT_, INJ, MINR) = (P[i] for i in range(15))
    AUSN = f'LEFT({SYS},4)="АУСН"'
    IPUSN = f'AND({FORM}="ИП",NOT({AUSN}))'

    h = 4 + len(params) + 1
    keys = ["Месяц"] + [k for k, _ in MONTHLY_COLS]
    xnames = monthly_names(m["code"])
    heads = ["Месяц"] + [xnames[k] for k, _ in MONTHLY_COLS]
    ADR = f'{SYS}="АУСН ДР"'
    col = {k: get_column_letter(i) for i, k in enumerate(keys, start=1)}
    for i, t in enumerate(heads, start=1):
        cell = ws.cell(h, i, t)
        cell.font, cell.fill, cell.alignment, cell.border = bold, head, wrap, border
    ws.row_dimensions[h].height = 48
    f0 = h + 1
    for i in range(1, 13):
        r = f0 + i - 1
        L = {k: f"{c}{r}" for k, c in col.items()}
        rng = lambda k: f"{col[k]}${f0}:{col[k]}{r}"       # с января по этот месяц
        prv = lambda k: f"{col[k]}{r - 1}" if i > 1 else "0"
        mo = rows[i - 1]
        f = {
            "Месяц": MONTH_NAMES[i - 1],
            "Выручка": mo["Выручка"], "Расходы": mo["Расходы"], "Зарплата": mo["Зарплата"],
            "Общепит": f"=IF({AUSN},0,{L['Выручка']}*IF({i}>={START},{SHARE}/100,0))",
            "НДС": f"=IF({AUSN},0,({L['Выручка']}-{L['Общепит']})*{VAT}/(100+{VAT}))",
            "Доход": f"={L['Выручка']}-{L['НДС']}",
            "Доход нараст": f"=SUM({rng('Доход')})",
            "Взносы сотр": (f"=IF(OR({AUSN},{STAFF}=0),0,{STAFF}*(IF({MSP}=1,"
                            f"MIN({L['Зарплата']}/{STAFF},1.5*{MROT_})*0.3+MAX({L['Зарплата']}/{STAFF}-1.5*{MROT_},0)*0.15,"
                            f"MIN({L['Зарплата']}/{STAFF},MAX({BASE}-{('SUM(' + col['Зарплата'] + '$' + str(f0) + ':' + col['Зарплата'] + str(r - 1) + ')') if i > 1 else '0'}/{STAFF},0))*0.3"
                            f"+MAX({L['Зарплата']}/{STAFF}-MAX({BASE}-{('SUM(' + col['Зарплата'] + '$' + str(f0) + ':' + col['Зарплата'] + str(r - 1) + ')') if i > 1 else '0'}/{STAFF},0),0)*0.151)"
                            f"+{L['Зарплата']}/{STAFF}*{INJ}/100))"),
            "Взносы ИП фикс": f"=IF({IPUSN},{FIX}/12,0)",
            "1% нараст": (f"=IF({IPUSN},MIN(MAX(IF({SYS}=\"УСН Д\",{L['Доход нараст']},"
                          f"{L['Доход нараст']}-SUM({rng('Расходы')})-SUM({rng('Зарплата')})-SUM({rng('Взносы сотр')}))"
                          f"-{THR},0)*0.01,{CAP}),0)"),
            "Перенос": (f"=IF({ADR},MAX(-{prv('База нараст')},0)+MAX({prv('Мин налог')}-{prv('Налог по ставке нараст')},0),0)"
                        if i > 1 else 0),
            "База нараст": (f"=IF({ADR},{L['Доход']}-{L['Расходы']}-{L['Зарплата']}-{L['Перенос']},"
                            f"IF(OR({SYS}=\"УСН Д\",{SYS}=\"АУСН Д\"),{L['Доход нараст']},{L['Доход нараст']}"
                            f"-SUM({rng('Расходы')})-SUM({rng('Зарплата')})-SUM({rng('Взносы сотр')})"
                            f"-SUM({rng('Взносы ИП фикс')})-{L['1% нараст']}))"),
            "Налог по ставке нараст": f"=MAX({L['База нараст']},0)*{RATE}/100",
            "Уменьшение нараст": (f"=IF({SYS}=\"УСН Д\",MIN(SUM({rng('Взносы сотр')})+SUM({rng('Взносы ИП фикс')})"
                                  f"+{L['1% нараст']},{L['Налог по ставке нараст']}*IF({STAFF}>0,0.5,1)),0)"),
            "Мин налог": (f"=IF({ADR},{L['Доход']}*{MINR}/100,"
                          + (f"{L['Доход нараст']}*{MINR}/100)" if i == 12 else "0)")),
            "Налог нараст": (f"=IF({ADR},{prv('Налог нараст')}+MAX({L['Налог по ставке нараст']},{L['Мин налог']}),"
                             f"MAX({L['Налог по ставке нараст']}-{L['Уменьшение нараст']},{L['Мин налог']}))"),
            "Налог за месяц": f"={L['Налог нараст']}-{prv('Налог нараст')}",
            "Нагрузка": (f"={L['Налог за месяц']}+{L['НДС']}+{L['Взносы сотр']}+{L['Взносы ИП фикс']}"
                         f"+{L['1% нараст']}-{prv('1% нараст')}"),
            "Прибыль": f"={L['Выручка']}-{L['Расходы']}-{L['Зарплата']}",
            "Чистая": f"={L['Прибыль']}-{L['Нагрузка']}",
            "Платёж": (f"=IF({AUSN},{L['Налог за месяц']},"
                       + (f"SUM({col['Налог за месяц']}{r - 2}:{col['Налог за месяц']}{r})" if i % 3 == 0 else "0")
                       + ")"),
        }
        for k, v in f.items():
            cell = ws[L[k]]
            cell.value = v
            cell.border = border
            if k != "Месяц":
                cell.number_format = money
            if k in ("Выручка", "Расходы", "Зарплата"):
                cell.fill = inp
    tr = f0 + 12
    ws.cell(tr, 1, "Итого за год")
    for k in keys:
        cell = ws[f"{col[k]}{tr}"]
        if k != "Месяц":
            summed = k in MONTHLY_SUM or (m["code"] == "АУСН ДР" and k in ("База нараст", "Налог по ставке нараст",
                                                                           "Мин налог"))
            cell.value = (f"=SUM({col[k]}{f0}:{col[k]}{tr - 1})" if summed else f"={col[k]}{tr - 1}")
            cell.number_format = money
        cell.font, cell.fill, cell.border = bold, tot, border
    ws.cell(tr + 2, 1, "Налоговая нагрузка за год, % от выручки")
    ws.cell(tr + 2, 2, f"=IF({col['Выручка']}{tr}=0,0,{col['Нагрузка']}{tr}/{col['Выручка']}{tr})").number_format = "0.0%"
    notes = [
        "Как читать. «С начала года» — нарастающий итог, как в декларации: УСН считается за квартал, полугодие, "
        "9 месяцев и год, налог за месяц — разница между соседними месяцами.",
        "Платёж налога в бюджет: УСН — раз в квартал (аванс до 28-го числа после квартала, за год — до 28 марта "
        "у ООО и до 28 апреля у ИП); АУСН — каждый месяц, до 25-го числа следующего месяца.",
        "Взносы за сотрудников и взносы ИП учтены в том месяце, за который начислены. Для уменьшения УСН "
        "«Доходы» взносы за сотрудников должны быть уплачены в том же периоде: взносы за декабрь, уплаченные "
        "в январе, уменьшают налог уже следующего года.",
        "Минимальный налог: на УСН «Доходы минус расходы» — 1% от доходов за год, сравнивается с обычным только "
        "в декабре; на АУСН «Доходы минус расходы» — 3% от доходов месяца, сравнивается каждый месяц, разница и "
        "убыток переносятся в расходы следующих месяцев (ст. 9 Закона 17-ФЗ).",
        "У ООО не показан НДФЛ с дивидендов собственника.",
    ]
    for n, t in enumerate(notes, start=tr + 4):
        ws.cell(n, 1, t)
    ws.column_dimensions["A"].width = 48
    ws.column_dimensions["B"].width = 16
    for i in range(3, len(keys) + 1):
        ws.column_dimensions[get_column_letter(i)].width = 16
    ws.freeze_panes = ws.cell(f0, 2)

    # Лист 2. Платёжный календарь — формулы ссылаются на лист «По месяцам»
    pc = wb.create_sheet("Платёжный календарь")
    pc["A1"] = "Платёжный календарь: что, до какого числа и сколько платить"
    pc["A1"].font = Font(bold=True, size=14)
    pc.append([])
    pc.append(["Срок уплаты", "Что платим", "Сумма, ₽"])
    for c in range(1, 4):
        cell = pc.cell(3, c)
        cell.font, cell.fill, cell.border = bold, head, border
    first = 4
    for pay in monthly_payments(m):
        yy, mm, dd = pay["date"]
        refs = "+".join(f"'По месяцам'!{col[k]}{f0 + i - 1}" for k, i in pay["refs"])
        formula = f"=({refs})/3" if pay["factor"] != 1 else f"={refs}"
        pc.append([f"{dd} {MONTHS_GEN[mm - 1]} {yy}", pay["what"], formula])
        pc.cell(pc.max_row, 3).number_format = money
        for c in range(1, 4):
            pc.cell(pc.max_row, c).border = border
    last = pc.max_row
    pc.append(["Итого", "", f"=SUM(C{first}:C{last})"])
    pc.cell(pc.max_row, 3).number_format = money
    for c in range(1, 4):
        cell = pc.cell(pc.max_row, c)
        cell.font, cell.fill, cell.border = bold, tot, border
    pc.append([])
    pc.append(["Итого совпадает с налоговой нагрузкой за год на листе «По месяцам». Аванс УСН уже уменьшен на "
               "взносы — платите ровно эту сумму."])
    pc.column_dimensions["A"].width = 20
    pc.column_dimensions["B"].width = 62
    pc.column_dimensions["C"].width = 18
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Интерфейс
# ---------------------------------------------------------------------------
st.set_page_config(page_title="Калькулятор налогов", page_icon="🧮", layout="wide")


def parse_money(text: str):
    """«22 300 000», «22300000,50», «22 300 000 ₽» → число; None, если это не число."""
    clean = str(text).replace("\u00a0", "").replace(" ", "").replace("₽", "").replace(",", ".")
    try:
        value = float(clean)
    except ValueError:
        return None
    return round(value) if value >= 0 else None


# Значения полей по умолчанию. Всё, что введено, хранится в адресе страницы (?income=...),
# поэтому обновление браузера цифры не сбрасывает; ещё их можно восстановить из скачанного Excel.
DEFAULTS = {
    "income": "12 000 000", "expenses": "5 000 000", "input_vat": "0", "staff": 2, "payroll": "1 200 000",
    "clients_vat": False, "vat_discount": 15, "rate_kind": "Обычная: 6% и 15%",
    "lg_d": None, "lg_dr": None, "lg_ooo": True, "msp": False,
    "psn_on": False, "psn_pvd": "1 000 000", "psn_share": 100, "psn_staff": 0, "prev_income": "12 000 000",
    "growth": 0, "year": 2026, "vat_prev": "0",
    "food_on": False, "food_share": 90, "food_new": False, "food_prev_total": "12 000 000",
    "food_prev_food": "11 000 000", "food_pay": "1 200 000", "food_staff": 2.0, "food_months": 12,
    "food_region": "0", "food_soft": False, "food_raise": False,
}
RATE_KINDS = ["Обычная: 6% и 15%", "Льготная ставка региона"]


def encode(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def decode(key: str, raw):
    """Строка из адреса или Excel → значение поля; при ошибке — значение по умолчанию."""
    default = DEFAULTS[key]
    raw = "" if raw is None else str(raw).strip()
    try:
        if key in ("lg_d", "lg_dr"):
            return None if raw == "" else float(raw.replace(",", "."))
        if key == "food_staff":
            return round(float(raw.replace(",", ".")), 2)
        if isinstance(default, bool):
            return raw in ("1", "True", "true", "да")
        if isinstance(default, int):
            return int(float(raw.replace(",", ".")))
        if key == "rate_kind":
            return raw if raw in RATE_KINDS else default
        value = parse_money(raw)
        return default if value is None else rub(value)[:-2]
    except ValueError:
        return default


ss = st.session_state
if "_saved" not in ss:
    ss["_saved"] = {k: decode(k, st.query_params[k]) if k in st.query_params else d for k, d in DEFAULTS.items()}
for k in DEFAULTS:
    # поле, которое было скрыто (например, льготная ставка), получает прежнее значение обратно
    if k not in ss:
        ss[k] = ss["_saved"][k]


def money_input(label: str, key: str, help: str | None = None) -> int:
    """Поле для суммы: цифры разделяются пробелами по три."""
    def reformat():
        value = parse_money(ss[key])
        if value is not None:
            ss[key] = rub(value)[:-2]

    st.text_input(label, key=key, help=help, on_change=reformat)
    value = parse_money(ss[key])
    if value is None:
        st.error("Введите сумму цифрами, например 22 300 000")
        return 0
    return value


st.title("🧮 Какую систему налогообложения выбрать")
st.caption("ИП и ООО: УСН, ОСНО, АУСН, патент. Расчёт на 2026 или 2027 год. Расчёт ориентировочный — "
           "итоговое решение принимает бухгалтер с учётом всех обстоятельств.")

with st.sidebar:
    st.header("Исходные данные")
    with st.expander("📂 Открыть сохранённый расчёт"):
        st.caption("Выберите файл Excel, который раньше скачали из калькулятора, — все цифры подставятся сами.")
        uploaded = st.file_uploader("Файл расчёта", type=["xlsx"], label_visibility="collapsed")
        if uploaded is not None and ss.get("_loaded_file") != uploaded.file_id:
            loaded = load_xlsx(uploaded)
            if loaded:
                for k, v in loaded.items():
                    ss[k] = ss["_saved"][k] = v
                st.success("Расчёт загружен.")
            else:
                st.error("В этом файле нет сохранённых данных калькулятора. "
                         "Подходит только файл, скачанный кнопкой «Скачать расчёт в Excel».")
            ss["_loaded_file"] = uploaded.file_id

    year = st.radio("Год расчёта", list(YEAR_PARAMS), key="year", horizontal=True,
                    help="2027: взносы ИП за себя 61 154 ₽ + 1% (не больше 342 923 ₽), освобождение УСН от НДС — "
                         "до 20 млн ₽ (228-ФЗ), лимит патента 15 млн ₽. Тарифы взносов за сотрудников, МРОТ, предельная база "
                         "и лимиты УСН на 2027 год взяты как в 2026-м — их ещё не утвердили.")
    set_year(year)
    income = money_input("Выручка за год (с НДС), ₽", "income",
                         help="Всё, что платят клиенты за год, включая НДС, если он есть.")
    vat_prev_in = money_input(f"Доход за {year - 1} год — для освобождения от НДС на УСН, ₽", "vat_prev",
                              help=f"Освобождение от НДС на УСН в {year} году — если доход за {year - 1} год "
                                   f"и выручка {year} года не больше {rub(YEAR_PARAMS[year]['USN_VAT_FREE'])} "
                                   "(п. 1 ст. 145 НК; 228-ФЗ сохранил 20 млн ₽ на 2026–2029 годы). Доход прошлого года "
                                   "на любой системе, в том числе на ОСНО, без НДС и без вычета расходов. "
                                   "0 — взять выручку этого года.")
    expenses = money_input("Расходы за год, ₽", "expenses",
                           help="Без зарплаты и взносов — их укажите ниже.")
    input_vat = money_input("в т.ч. входящий НДС к вычету, ₽", "input_vat",
                            help="НДС из счетов поставщиков, которые работают с НДС 22%. Эта сумма уже входит "
                                 "в «Расходы за год». Её принимают к вычету на ОСНО и на УСН со ставкой НДС 22%. "
                                 "На УСН с НДС 5% или 7% вычета нет. Если поставщики без НДС — оставьте 0.")
    max_input_vat = expenses * VAT / (1 + VAT)
    if input_vat > max_input_vat:
        st.warning(f"Входящий НДС не может быть больше {rub(max_input_vat)}: столько НДС было бы, "
                   "если бы все расходы были от поставщиков с НДС 22%.")
    elif expenses and input_vat:
        st.caption(f"Это {input_vat / max_input_vat * 100:.0f}% от максимально возможного НДС в ваших расходах "
                   f"({rub(max_input_vat)}).")
    staff = st.number_input("Количество сотрудников", min_value=0, step=1, key="staff")
    payroll = money_input("Зарплата сотрудников за год (начислено), ₽", "payroll",
                          help="Начисленная зарплата до вычета НДФЛ, без взносов. Взносы с неё калькулятор "
                               "считает сам — отдельно по каждой системе налогообложения.")
    zp_box = st.empty()   # строка «Страховые взносы с зарплаты» — заполняется после выбора тарифа взносов
    clients_vat = st.checkbox("Клиентам важен входящий НДС", key="clients_vat",
                              help="Клиенты — компании на ОСНО, которым нужен вычет НДС.")
    vat_discount = 0
    if clients_vat:
        vat_discount = st.slider("Скидка, которую потребуют клиенты без НДС, %", 0, 25, key="vat_discount",
                                 help="Насколько придётся снизить цену, если вы не выставляете НДС 22%.")

    st.subheader("Ставка УСН")
    rate_kind = st.radio("Ставка УСН", RATE_KINDS, key="rate_kind", label_visibility="collapsed",
                         help="Регион своим законом может снизить ставку УСН. Например, в Санкт-Петербурге.")
    usn_rates = {"ИП": (6.0, "", 15.0, ""), "ООО": (6.0, "", 15.0, "")}
    if rate_kind == "Льготная ставка региона":
        lg_d = st.number_input("Льготная ставка УСН «Доходы», %", min_value=0.0, max_value=6.0,
                               value=None, step=0.5, placeholder="введите ставку региона", key="lg_d")
        lg_dr = st.number_input("Льготная ставка УСН «Доходы минус расходы», %", min_value=0.0,
                                max_value=15.0, value=None, step=0.5, placeholder="введите ставку региона",
                                key="lg_dr")
        lg_ooo = st.checkbox("Льгота действует и для ООО", key="lg_ooo",
                             help="Снимите галочку, если по закону региона льгота только для ИП.")
        if lg_d is None and lg_dr is None:
            st.caption("Введите ставку хотя бы по одному объекту. Пока поле пустое, считается обычная ставка.")
        lg = (6.0 if lg_d is None else lg_d, "" if lg_d is None else " (льгота)",
              15.0 if lg_dr is None else lg_dr, "" if lg_dr is None else " (льгота)")
        usn_rates["ИП"] = lg
        if lg_ooo:
            usn_rates["ООО"] = lg

    with st.expander("Тарифы взносов"):
        msp = st.checkbox("Льготный тариф взносов МСП (15% свыше 1,5 МРОТ)", key="msp",
                          help="С 2026 года льгота сохранена не для всех отраслей — уточните по своему ОКВЭД.")
    if payroll and staff:
        zp_sc, _ = staff_contrib(payroll, staff, msp)
        zp_pct = f"{zp_sc / payroll * 100:.1f}%".replace(".", ",")
        zp_box.markdown(
            f"**Страховые взносы с этой зарплаты, ₽**  \n"
            f"УСН, ОСНО, патент: **{rub(zp_sc)}** ({zp_pct}{', тариф МСП' if msp else ''}) — "
            f"зарплата обходится в {rub(payroll + zp_sc)}  \n"
            f"АУСН: **0 ₽** — зарплата обходится в {rub(payroll)}, взносы за сотрудников не платятся")
    elif payroll:
        zp_box.caption("Укажите количество сотрудников — без него взносы с зарплаты не посчитать.")

    st.subheader("Патент")
    psn = None
    if st.checkbox("Посчитать патент для ИП", key="psn_on",
                   help="Патент на часть или всю выручку, остальное — на УСН. Плюс проверка права "
                        "на патент в 2026, 2027 и 2028 годах."):
        pvd = money_input("Потенциальный доход по патенту за год, ₽", "psn_pvd",
                          help="Из закона субъекта о ПСН на 12 месяцев, по всем патентам вместе. "
                               "Налог по патенту = 6% от этой суммы.")
        share = st.slider("Доля выручки на патенте, %", 0, 100, key="psn_share",
                          help="Какая часть выручки идёт от деятельности на патенте. Остальное — УСН.")
        st.caption(f"По патенту {rub(income * share / 100)}, по УСН {rub(income * (1 - share / 100))}. "
                   "Расходы делятся по той же доле.")
        psn_staff = st.number_input("Из них сотрудников на патенте", min_value=0, step=1, key="psn_staff",
                                    help=f"Не больше {PSN_STAFF}. Если есть — патент уменьшается на взносы "
                                         "не больше чем на 50%.")
        prev_income = money_input(f"Выручка за {year - 1} год — для права на патент "
                                  f"в {year} году, ₽", "prev_income",
                                  help=f"УСН и патент вместе. Лимит на {year} год — {rub(psn_limit(year))}.")
        if year == 2026:
          st.caption(f"Право на патент в {PSN_YEARS[1]} году проверяется по выручке {PSN_YEARS[0]} года — это поле "
                   f"«Выручка за год» вверху ({rub(income)}). На {PSN_YEARS[2]} год — по прогнозу выручки "
                   f"{PSN_YEARS[1]} года с учётом роста ниже.")
        growth = st.number_input("Рост выручки в 2027 и 2028 годах, % в год", min_value=-90, max_value=500,
                                 step=5, key="growth",
                                 help="Для прогноза: на сколько процентов в год вырастет выручка. 0 — останется как сейчас.")
        psn = dict(pvd=pvd, share=share, staff=int(psn_staff), prev_income=prev_income, growth=growth)

    st.subheader("Общепит")
    food = None
    if st.checkbox("Посчитать льготу общепита (ОКВЭД 56)", key="food_on",
                   help="Освобождение услуг общественного питания от НДС по подп. 38 п. 3 ст. 149 НК. "
                        "Проверка трёх условий по итогам прошлого года и варианты «льгота общепита» в сравнении."):
        food_share = st.slider("Доля выручки от общепита в этом году, %", 0, 100, key="food_share",
                               help="Какая часть выручки за год — услуги общественного питания. "
                                    "Остальное облагается НДС как обычно.")
        food_new = st.checkbox("Организация создана / ИП зарегистрирован в этом году", key="food_new",
                               help="В год создания условия о доходах, доле и зарплате не проверяются.")
        if not food_new:
            st.caption("Данные за прошлый год. Считаете следующий год — вводите данные текущего, "
                       "включая плановые выплаты до конца года.")
            f_total = money_input("Доходы за прошлый год — все поступления, ₽", "food_prev_total",
                                  help=f"Все доходы, не только от общепита. Предел — {rub(FOOD_LIMIT)}.")
            f_food = money_input("из них доходы от услуг общепита, ₽", "food_prev_food",
                                 help=f"Должно быть не меньше {FOOD_SHARE}% от всех доходов.")
            f_pay = money_input("Выплаты работникам по трудовым договорам за год, ₽", "food_pay",
                                help="По РСВ: сумма строк 140 минус строки 160 подразделов 3.2.1 за все месяцы. "
                                     "ГПД, самозанятые и дивиденды не входят.")
            f_staff = st.number_input("Среднесписочная численность за год, чел.", min_value=0.0, step=0.01,
                                      format="%.2f", key="food_staff",
                                      help="С двумя знаками, как в П-4 (письмо Минфина от 05.05.2025 "
                                           "№ 03-07-07/44576). Считается так: численность каждого месяца "
                                           "(дни в штате ÷ дни в месяце) сложить и разделить на 12. Пример: работник "
                                           "в штате с 04.05 по 09.10 и второй с 16.11: 0,90 + 4 + 0,29 + 0,50 + 1 = "
                                           "6,69; 6,69 ÷ 12 = 0,56. Без внешних совместителей и декретниц; "
                                           "неполное время — пропорционально часам.")
            f_months = st.number_input("Месяцев в году, за которые делим", min_value=1, max_value=12, step=1,
                                       key="food_months",
                                       help="12, если ИП или организация работали весь год — даже если работники "
                                            "были не все месяцы: это уже учтено в среднесписочной численности. "
                                            "Меньше 12 — только если деятельность началась в середине года.")
            f_region = money_input("Средняя зарплата по классу 56 ОКВЭД в регионе за прошлый год, ₽",
                                   "food_region",
                                   help="Среднемесячная номинальная начисленная зарплата по классу 56 «Деятельность "
                                        "по предоставлению продуктов питания и напитков» в целом за год — "
                                        "ЕМИСС, fedstat.ru (письмо ФНС от 01.02.2024 № СД-4-3/1079@).")
            if f_staff and f_months:
                f_avg = f_pay / f_staff / f_months
                f_need = round(f_region * f_staff * f_months, 2)
                st.caption(f"Среднемесячные выплаты: {rub(f_pay)} ÷ {f_staff:.2f} ÷ {f_months} = **{rub(f_avg)}**".replace(".", ",", 1)
                           + (f". Чтобы дотянуть до {rub(f_region)}, нужно выплат за год {rub(f_need)} — "
                              f"доплатить ещё **{rub(f_need - f_pay)}**." if f_region and f_need > f_pay else " — условие выполнено."))
            st.caption("Средняя зарплата по региону — на [fedstat.ru](https://fedstat.ru): поиск «среднемесячная "
                       "номинальная начисленная заработная плата», ОКВЭД2 класс 56, ваш регион, год.")
            f_raise = st.checkbox("Поднять зарплату до средней по региону", key="food_raise",
                                  help="Сценарий для выполнения условия о зарплате. В вариантах «льгота "
                                       "общепита» ФОТ = средняя по региону × 12 × число сотрудников (поле "
                                       "«Количество сотрудников» вверху), взносы — с этого ФОТ. Варианты без "
                                       "льготы считаются с текущим ФОТ.")
            f_soft = False
            if year == 2026:
                f_soft = st.checkbox("С 01.01.2026 утрачено освобождение по ст. 145 на УСН или право на ПСН",
                                     key="food_soft",
                                     help="Послабление 104-ФЗ: с 01.04.2026 по 31.12.2026 условие о зарплате не "
                                          f"проверяется при доходе за 2025 год до {rub(FOOD_SOFT_LIMIT)}.")
        else:
            f_total = f_food = f_pay = f_region = 0
            f_staff, f_months, f_soft, f_raise = 0, 12, False, False
        food = dict(share=food_share, new=food_new, prev_total=f_total, prev_food=f_food, pay=f_pay,
                    staff=float(f_staff), pay_months=int(f_months), region=f_region, soft=f_soft,
                    **{"raise": f_raise})
        food.update({k: v for k, v in food_check(food).items() if k != "share"})

    st.caption("💾 Введённые цифры сохраняются в адресе страницы: если обновить браузер, они не пропадут. "
               "Чтобы вернуться к расчёту позже, добавьте страницу в закладки или скачайте расчёт в Excel.")

# запоминаем введённое: в памяти сессии и в адресе страницы
for k in DEFAULTS:
    if k in ss:
        ss["_saved"][k] = ss[k]
st.query_params.from_dict({k: encode(v) for k, v in ss["_saved"].items() if v != DEFAULTS[k]})

input_vat = min(input_vat, expenses * VAT / (1 + VAT))
p = dict(income=income, expenses=expenses, payroll=payroll, staff=int(staff), clients_vat=clients_vat,
         vat_discount=vat_discount, usn_rates=usn_rates, msp=msp, input_vat=input_vat, psn=psn, food=food,
         vat_prev=vat_prev_in,
         saved=dict(ss["_saved"]))

if income <= 0:
    st.info("Введите выручку за год в панели слева.")
    st.stop()

rows = calc_all(p)
available = [r for r in rows if r["Доступен"]]
best = min(available, key=lambda r: r["Итого"]) if available else None
years = psn_forecast(p) if psn else None

if best:
    c1, c2, c3, c4 = st.columns(4)
    # своя плашка вместо st.metric: длинное название режима переносится, а не обрезается многоточием
    c1.markdown(f'<div style="font-size:14px;margin-bottom:4px">Самый выгодный режим</div>'
                f'<div style="font-size:21px;font-weight:600;line-height:1.3;color:#0B4D12">'
                f'{best["Название"]}</div>', unsafe_allow_html=True)
    c2.metric("Прибыль до налогов", rub(best["Прибыль до налогов"]),
              help="Выручка с НДС минус расходы и зарплата сотрудников. Одинакова для всех вариантов.")
    c3.metric("Налоговая нагрузка", rub(best["Итого"]), f"{best['% от дохода']:.1f}% от выручки", delta_color="off")
    c4.metric("Чистая прибыль после налогов", rub(best["Собственнику"]),
              help="Прибыль до налогов минус налоговая нагрузка. У ООО — после НДФЛ с дивидендов.")

if years:
    level, text = psn_verdict(years)
    getattr(st, level)("**Патент.** " + text)

if food:
    if food["problems"]:
        st.error("**Общепит.** Освобождения от НДС нет: " + "; ".join(food["problems"]) + ".")
    elif food["months"] < 12:
        st.warning(f"**Общепит.** Освобождение от НДС есть с апреля по декабрь 2026 года — по послаблению 104-ФЗ.")
    else:
        st.success("**Общепит.** Освобождение от НДС по подп. 38 п. 3 ст. 149 НК есть: все условия выполнены.")

tab_cmp, tab_month, tab_psn, tab_food, tab_detail, tab_warn, tab_about = st.tabs(
    ["📊 Сравнение", "📅 По месяцам", "🗓 Патент по годам", "🍽 Общепит", "🔍 Подробный расчёт",
     "⚠️ Предупреждения", "ℹ️ Допущения"])

with tab_cmp:
    df = pd.DataFrame(rows).sort_values(["Доступен", "Итого"], ascending=[False, True])
    df["Статус"] = df.apply(lambda r: "✅ доступен" if r["Доступен"] else "⛔ " + "; ".join(r["Причины"]), axis=1)
    cols = (["Название"] + COMPONENTS + ["Итого", "% от дохода", "Чистая прибыль", "Собственнику"]
            + SALARY_COLS + ["Статус"])
    show = df[cols].rename(columns={"Название": "Режим"}).reset_index(drop=True)
    best_name = best["Название"] if best else None

    st.markdown("**Как читать график.** Каждая полоса — один вариант: кто платит (ИП или ООО) и по какой системе. "
                "Длина полосы — сколько налогов и взносов придётся заплатить за год. Цветные части полосы "
                "показывают, из чего сложилась сумма: налог, НДС, взносы, НДФЛ с дивидендов. Справа от полосы — "
                "общая сумма в рублях и её доля от выручки. Сверху самый выгодный вариант (★), внизу самый дорогой. "
                "Бледные полосы со значком ⛔ — варианты, которые вам недоступны. "
                "Наведите мышь на часть полосы, чтобы увидеть точную сумму.")

    chart = show  # уже отсортировано: доступные по возрастанию нагрузки, недоступные в конце
    labels = [("★ " if n == best_name else ("⛔ " if s.startswith("⛔") else "")) + n
              for n, s in zip(chart["Режим"], chart["Статус"])]
    opacity = [0.35 if s.startswith("⛔") else 1.0 for s in chart["Статус"]]
    fig = go.Figure()
    for comp in COMPONENTS:
        if not chart[comp].any():
            continue
        fig.add_trace(go.Bar(
            name=CHART_NAMES[comp], x=chart[comp] / 1_000_000, y=labels, orientation="h",
            marker=dict(color=CHART_COLORS[comp], opacity=opacity), customdata=chart[comp],
            hovertemplate="%{y}<br>" + CHART_NAMES[comp] + ": %{customdata:,.0f} ₽<extra></extra>"))
    for y, v, pct in zip(labels, chart["Итого"], chart["% от дохода"]):
        fig.add_annotation(x=v / 1_000_000, y=y, text=f"  {rub(v)} · {pct:.1f}%".replace(".", ","),
                           showarrow=False, xanchor="left", font=dict(size=12))
    fig.update_layout(title="Налоговая нагрузка за год: из чего складывается сумма",
                      barmode="stack", yaxis=dict(autorange="reversed"),
                      xaxis=dict(title="млн ₽", tickformat=",.1f", range=[0, chart["Итого"].max() / 1_000_000 * 1.3]),
                      legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0),
                      height=40 * len(chart) + 180,
                      margin=dict(l=10, r=10, t=90, b=10), separators=", ")
    st.plotly_chart(fig, width="stretch")

    st.markdown("**Из чего складывается сумма.** По каждому варианту: сколько уходит на сам налог, НДС, взносы "
                "и НДФЛ с дивидендов. Сумма этих граф — налоговая нагрузка. Прибыль до налогов — выручка с НДС "
                "минус расходы и зарплата сотрудников. Чистая прибыль после налогов — прибыль до налогов минус "
                "налоги и взносы бизнеса. У ООО собственник получает деньги дивидендами, поэтому отдельно "
                "показано, сколько останется ему после НДФЛ с дивидендов.")
    names_map = {
        "Режим": "Вариант",
        "Налог": "Налог по системе (УСН / НДФЛ / на прибыль)",
        "Патент": "Налог по патенту",
        "НДС": "НДС к уплате",
        "Взносы ИП за себя": "Взносы ИП за себя",
        "Взносы за сотрудников": "Взносы за сотрудников",
        "НДФЛ с дивидендов": "НДФЛ с дивидендов собственника ООО",
        "Потери без НДС": "Скидка клиентам за работу без НДС",
        "Доплата зарплаты": "Доплата зарплаты до средней по региону",
        "Итого": "Налоговая нагрузка, ₽",
        "% от дохода": "Налоговая нагрузка, % от выручки",
        "Чистая прибыль": "Чистая прибыль после налогов, ₽",
        "Собственнику": "Чистая прибыль собственнику ООО (после НДФЛ с дивидендов), ₽",
        "Зарплата": "Зарплата сотрудников, ₽",
        "Зарплата со взносами": "Зарплата вместе со взносами, ₽",
        "Статус": "Доступен ли",
    }
    money_cols = COMPONENTS + ["Итого", "Чистая прибыль", "Собственнику"] + SALARY_COLS
    table = show.copy()
    for c in money_cols:
        table[c] = table[c].map(lambda v: f"{v:,.0f}".replace(",", " "))
    table.loc[~table["Режим"].str.startswith("ООО"), "Собственнику"] = "—"
    table["% от дохода"] = table["% от дохода"].map(lambda v: f"{v:.1f}%".replace(".", ","))
    table = table.drop(columns=[c for c in OPTIONAL + tuple(SALARY_COLS) if not table[c].ne("0").any()])
    table = table.rename(columns=names_map)

    def highlight(row):
        if row["Вариант"] == best_name:
            return ["background-color: #C9F29B; color: #0B4D12; font-weight: 600"] * len(row)
        if row["Доступен ли"].startswith("⛔"):
            return ["color: #999999"] * len(row)
        return [""] * len(row)

    # Обычная HTML-таблица: заголовки и названия вариантов переносятся по словам, ничего не обрезается
    styled = (table.style.apply(highlight, axis=1).hide(axis="index")
              .set_table_attributes('class="cmp-table"'))
    st.markdown("""
<style>
.cmp-wrap {overflow-x: auto;}
.cmp-table {border-collapse: collapse; width: 100%; font-size: 14px;}
.cmp-table th, .cmp-table td {border: 1px solid #DCE8CF; padding: 6px 8px; vertical-align: top;}
.cmp-table th {background: #E6F8CF; font-weight: 600; text-align: left; white-space: normal;
               word-break: normal; overflow-wrap: break-word; min-width: 90px;}
.cmp-table td {text-align: right; white-space: nowrap;}
.cmp-table td:first-child {text-align: left; white-space: normal; min-width: 220px;}
.cmp-table td:last-child {text-align: left; white-space: normal;}
</style>
""", unsafe_allow_html=True)
    # без отступов и пустых строк, иначе Markdown примет часть таблицы за блок кода
    html = "".join(line.strip() for line in styled.to_html().splitlines())
    st.markdown(f'<div class="cmp-wrap">{html}</div>', unsafe_allow_html=True)

    try:
        xlsx = build_xlsx(p, rows, best, years)
    except ImportError:
        st.warning("Для скачивания в Excel поставьте библиотеку: закройте калькулятор (Ctrl+C в чёрном окне), "
                   "выполните `pip install openpyxl` и снова `streamlit run app.py`.")
    else:
        st.download_button("📥 Скачать расчёт в Excel", xlsx, file_name="Расчёт налогов.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           type="primary")
        st.caption("В файле три листа: исходные данные, сравнение всех вариантов и «Из чего сложилась сумма» — расчёт по шагам для каждого варианта: откуда берётся число, на что умножается и что вычитается.")

with tab_psn:
    if not years:
        st.info("Включите «Посчитать патент для ИП» в панели слева: появятся варианты «ПСН + УСН» в сравнении "
                "и проверка права на патент по годам.")
    else:
        st.markdown(f"**Лимит выручки для патента** (УСН и патент вместе): {rub(PSN_LIMITS[2026])} в 2026 году, "
                    f"{rub(PSN_LIMITS[2027])} в 2027 году, {rub(PSN_LIMITS[2028])} с 2028 года. Проверяется дважды: "
                    "выручка за прошлый год — можно ли получить патент, и выручка с начала текущего года — "
                    "не слетит ли клиент в течение года. Если лимит превышен в течение года, право теряется "
                    "с начала срока патента: налог за весь срок пересчитывают по УСН, а уплаченный патент "
                    "засчитывают в налог УСН. Новый патент — не раньше следующего года.")
        g = psn["growth"]
        fig = go.Figure()
        fig.add_trace(go.Bar(
            name="Выручка года" + (f" (прогноз +{g}% в год)" if g > 0 else f" (прогноз {g}% в год)" if g else ""),
            x=[str(y["year"]) for y in years], y=[y["income"] / 1_000_000 for y in years],
            marker=dict(color=["#12A33A" if not y["problems"] else "#D9534F" for y in years]),
            customdata=[y["income"] for y in years], hovertemplate="%{x}: %{customdata:,.0f} ₽<extra></extra>"))
        fig.add_trace(go.Scatter(
            name="Лимит ПСН", x=[str(y["year"]) for y in years], y=[y["limit"] / 1_000_000 for y in years],
            mode="lines+markers", line=dict(color="#333333", dash="dash", shape="hvh"),
            hovertemplate="Лимит %{x}: %{y:,.0f} млн ₽<extra></extra>"))
        fig.update_layout(title="Выручка и лимит патента по годам: зелёный — патент можно, красный — нельзя",
                          yaxis=dict(title="млн ₽", tickformat=",.1f"), height=360, separators=", ",
                          legend=dict(orientation="h", yanchor="bottom", y=1.0, x=0),
                          margin=dict(l=10, r=10, t=90, b=10))
        st.plotly_chart(fig, width="stretch")

        lines = []
        for y in years:
            psn_total = None if y["problems"] else y["psn"]["Итого"]
            usn_total = y["usn"]["Итого"] if y["usn"] else None
            lines.append({
                "Год": str(y["year"]),
                "Лимит ПСН": rub(y["limit"]),
                "Выручка прошлого года": rub(y["prev"]),
                "Выручка года": rub(y["income"]),
                "Патент": "✅ можно" if not y["problems"] else "⛔ " + "; ".join(y["problems"]),
                "Нагрузка с патентом": (f"{rub(psn_total)} ({y['psn']['Режим']})"
                                        if psn_total is not None else "—"),
                "Нагрузка на УСН без патента": (f"{rub(usn_total)} ({y['usn']['Режим']})"
                                                if usn_total is not None else "—"),
                "Экономия от патента": (rub(usn_total - psn_total)
                                        if psn_total is not None and usn_total is not None else "—"),
            })
        html = pd.DataFrame(lines).style.hide(axis="index").set_table_attributes('class="cmp-table"').to_html()
        st.markdown('<div class="cmp-wrap">' + "".join(l.strip() for l in html.splitlines()) + "</div>",
                    unsafe_allow_html=True)
        st.caption("Прогноз на 2027–2028 годы: выручка, расходы и ФОТ растут на заданный процент в год, выручка "
                   "идёт равномерно по месяцам. Потенциальный доход по патенту и ставки взносов взяты как в 2026 "
                   "году — на 2027–2028 годы они ещё не утверждены. Подробный расчёт 2026 года — в сравнении "
                   "и на вкладке «Подробный расчёт», варианты «ИП · ПСН + УСН».")

with tab_food:
    if not food:
        st.info("Включите «Посчитать льготу общепита» в панели слева: появится проверка права на освобождение "
                "от НДС и варианты «льгота общепита» в сравнении.")
    else:
        st.markdown("**Освобождение услуг общепита от НДС** (подп. 38 п. 3 ст. 149 НК). Все три условия должны "
                    "выполняться по итогам прошлого года: доходы не больше "
                    f"{rub(FOOD_LIMIT)}, доля общепита не меньше {FOOD_SHARE}%, среднемесячные выплаты работникам "
                    "не ниже средней зарплаты по классу 56 ОКВЭД в регионе.")
        if food["new"]:
            st.info(food["note"])
        else:
            lines = [{"Условие": n, "Расчёт": v, "Норма": norm, "Выполнено": "✅ да" if ok else "⛔ нет"}
                     for n, v, norm, ok in food["conds"]]
            html = pd.DataFrame(lines).style.hide(axis="index").set_table_attributes('class="cmp-table"').to_html()
            st.markdown('<div class="cmp-wrap">' + "".join(l.strip() for l in html.splitlines()) + "</div>",
                        unsafe_allow_html=True)
            if food["note"]:
                st.warning(food["note"])
        if food["problems"]:
            st.error("Освобождения нет: " + "; ".join(food["problems"]) + ". Услуги общепита облагаются НДС "
                     "как обычно — варианты «льгота общепита» в сравнении показаны недоступными.")

        food_rows = [r for r in rows if FOOD_TAG in r["Режим"]]
        plain = [r for r in rows if FOOD_TAG not in r["Режим"] and r["Доступен"]
                 and not r["Режим"].startswith(("ПСН", "АУСН"))]
        if food_rows and not food["problems"] and plain:
            bf = min([r for r in food_rows if r["Доступен"]] or food_rows, key=lambda r: r["Итого"])
            bp = min(plain, key=lambda r: r["Итого"])
            c1, c2, c3 = st.columns(3)
            c1.metric("Лучший вариант с льготой", rub(bf["Итого"]), bf["Название"], delta_color="off")
            c2.metric("Лучший вариант без льготы (отказ)", rub(bp["Итого"]), bp["Название"], delta_color="off")
            c3.metric("Выгода от льготы", rub(bp["Итого"] - bf["Итого"]),
                      help="Разница нагрузки за год: налоги и взносы плюс доплата зарплаты до средней по региону. "
                           "Если отрицательная — льгота не окупает повышение зарплаты или большой входной НДС, "
                           "выгоднее работать с НДС.")
            if bp["Итого"] < bf["Итого"]:
                st.error(f"Льгота невыгодна: лучший вариант без неё ({bp['Название']}) дешевле на "
                         f"{rub(bf['Итого'] - bp['Итого'])} в год с учётом доплаты зарплаты.")
            else:
                st.success(f"Льгота выгодна: {bf['Название']} дешевле лучшего варианта без льготы на "
                           f"{rub(bp['Итого'] - bf['Итого'])} в год с учётом доплаты зарплаты.")
            pairs = []
            for r in food_rows:
                twin = next((x for x in rows if x["Название"] == r["Название"].replace(FOOD_TAG, "")), None)
                if twin:
                    pairs.append({"Вариант": twin["Название"], "НДС без льготы": rub(twin["НДС"]),
                                  "НДС с льготой": rub(r["НДС"]), "Нагрузка без льготы": rub(twin["Итого"]),
                                  "Нагрузка с льготой": rub(r["Итого"]),
                                  "Разница": rub(twin["Итого"] - r["Итого"])})
            if pairs:
                st.markdown("**По каждому варианту: с льготой и без неё**")
                html = pd.DataFrame(pairs).style.hide(axis="index").set_table_attributes('class="cmp-table"').to_html()
                st.markdown('<div class="cmp-wrap">' + "".join(l.strip() for l in html.splitlines()) + "</div>",
                            unsafe_allow_html=True)
        if vat_free(p):
            st.caption(f"Выручка не больше {rub(USN_VAT_FREE)}: на УСН НДС и так не платится, льгота общепита "
                       "влияет только на ОСНО.")
        st.caption("Как считается: освобождается выручка общепита (доля из поля слева), остальная облагается НДС. "
                   "Входной НДС принимается к вычету только в доле облагаемой выручки, остальной остаётся в расходах. "
                   "Ставка 5% или 7% на УСН определяется по всем доходам.")

with tab_month:
    st.markdown("**Расчёт по месяцам.** Выберите систему и впишите выручку, расходы и зарплату каждого месяца — "
                "налоги пересчитаются сразу. Сначала месяцы заполнены годовыми цифрами слева, делёнными на 12. "
                "Налог считается нарастающим итогом с начала года, как в декларации.")
    mc1, mc2, mc3 = st.columns(3)
    m_regime = mc1.selectbox("Система", list(MONTHLY_REGIMES), key="m_regime")
    m_form = mc2.radio("Кто", ["ИП", "ООО"], horizontal=True, key="m_form")
    m_ausn = MONTHLY_REGIMES[m_regime].startswith("АУСН")
    food_ok = bool(food) and not food["problems"]
    if m_ausn:
        mc3.caption("На АУСН НДС и страховые взносы за сотрудников и за себя не платятся.")
        m_vat, m_share, m_start = 0, 0, 1
    else:
        m_vat = mc3.selectbox("НДС на УСН", [0, 5, 7], key="m_vat",
                              index=0 if vat_free(p) else 1,
                              format_func=lambda v: (f"без НДС: доход до {rub(USN_VAT_FREE)} (ст. 145), не общепит" if v == 0
                                                     else f"{v}%"),
                              help=f"«Без НДС» — общее освобождение УСН по ст. 145 НК: доход за прошлый год "
                                   f"не больше {rub(USN_VAT_FREE)}. Это не льгота общепита. Если доход больше — "
                                   "выберите 5% или 7%, а льготу общепита задайте полем «Доля выручки от "
                                   "общепита» ниже: она освободит от НДС свою часть выручки.")
        mc4, mc5 = st.columns(2)
        m_share = mc4.number_input("Доля выручки от общепита, освобождённая от НДС, %", 0, 100, key="m_share",
                                   value=int(food["share"]) if food_ok else 0,
                                   help="Освобождение по подп. 38 п. 3 ст. 149 НК. 0 — льготы нет.")
        m_start = mc5.number_input("Освобождение действует с месяца №", 1, 12, key="m_start",
                                   value=13 - food["months"] if food_ok else 1)
    mp = monthly_params(m_regime, m_form, usn_rates[m_form][0::2], m_vat, m_share, m_start, int(staff), msp)

    def even(total):
        part = round(total / 12, 2)
        return [part] * 11 + [round(total - part * 11, 2)]
    seed = pd.DataFrame({"Месяц": MONTH_NAMES, "Выручка": even(income), "Расходы": even(expenses),
                         "Зарплата": even(payroll)})
    # таблица заполняется заново, когда меняются годовые цифры слева
    m_key = f"m_edit_{income}_{expenses}_{payroll}"
    edited = st.data_editor(
        seed, key=m_key, hide_index=True, disabled=["Месяц"], width="stretch",
        column_config={
            "Выручка": st.column_config.NumberColumn("Выручка (с НДС, если он есть), ₽", min_value=0, format="localized"),
            "Расходы": st.column_config.NumberColumn("Расходы без зарплаты, ₽", min_value=0, format="localized"),
            "Зарплата": st.column_config.NumberColumn("Зарплата сотрудников (начислено), ₽", min_value=0,
                                                      format="localized"),
        })
    m_rows = monthly_calc(mp, edited.to_dict("records"))
    m_tot = monthly_total(m_rows, mp)
    t1, t2, t3, t4 = st.columns(4)
    t1.metric("Выручка за год", rub(m_tot["Выручка"]))
    t2.metric("Налоговая нагрузка за год", rub(m_tot["Нагрузка"]),
              f"{m_tot['Нагрузка'] / m_tot['Выручка'] * 100:.1f}% от выручки".replace(".", ",")
              if m_tot["Выручка"] else None, delta_color="off")
    t3.metric("Налог к уплате за год", rub(m_tot["Налог нараст"]))
    t4.metric("Чистая прибыль после налогов", rub(m_tot["Чистая"]))
    shown = [k for k, _ in MONTHLY_COLS if k not in ("Расходы", "Зарплата")]
    if m_ausn:
        shown = [k for k in shown if k not in ("Общепит", "НДС", "Взносы сотр", "Взносы ИП фикс", "1% нараст",
                                               "Уменьшение нараст")]
    elif m_form == "ООО":
        shown = [k for k in shown if k not in ("Взносы ИП фикс", "1% нараст")]
    if MONTHLY_REGIMES[m_regime] not in ("УСН ДР", "АУСН ДР"):
        shown.remove("Мин налог")
    if MONTHLY_REGIMES[m_regime] != "УСН Д":
        shown = [k for k in shown if k != "Уменьшение нараст"]
    if not m_share:
        shown = [k for k in shown if k != "Общепит"]
    if MONTHLY_REGIMES[m_regime] != "АУСН ДР":
        shown.remove("Перенос")
    names = monthly_names(MONTHLY_REGIMES[m_regime])
    res = pd.DataFrame(m_rows + [m_tot])[["Месяц"] + shown].rename(columns=names)
    # HTML-таблица, как «Сравнение»: заголовки переносятся по словам, строка «Итого» выделена
    m_styled = (res.style.format({names[k]: lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",")
                                  for k in shown})
                .apply(lambda row: (["background-color: #C9F29B; font-weight: 600"] * len(row)
                                    if row["Месяц"] == "Итого за год" else [""] * len(row)), axis=1)
                .hide(axis="index").set_table_attributes('class="cmp-table m-table"'))
    st.markdown("""
<style>
.cmp-wrap {overflow-x: auto;}
.cmp-table {border-collapse: collapse; width: 100%; font-size: 14px;}
.cmp-table th, .cmp-table td {border: 1px solid #DCE8CF; padding: 6px 8px; vertical-align: top;}
.cmp-table th {background: #E6F8CF; font-weight: 600; text-align: left; white-space: normal;
               word-break: normal; overflow-wrap: break-word; min-width: 90px;}
.cmp-table td {text-align: right; white-space: nowrap;}
.m-table td:first-child {text-align: left; min-width: 110px;}
</style>
""", unsafe_allow_html=True)
    m_html = "".join(line.strip() for line in m_styled.to_html().splitlines())
    st.markdown(f'<div class="cmp-wrap">{m_html}</div>', unsafe_allow_html=True)
    st.caption("Платёж налога в бюджет: УСН — раз в квартал (аванс до 28-го числа после квартала, за год — до 28 "
               "марта у ООО и до 28 апреля у ИП), АУСН — каждый месяц до 25-го. Взносы учтены в месяце, за который "
               "начислены. Налог УСН «Доходы» уменьшается на взносы, уплаченные в том же квартале: взносы за "
               "сотрудников за декабрь, уплаченные в январе, уменьшают налог уже следующего года. Минимальный "
               "налог на УСН сравнивается с обычным только по итогам года, на АУСН — каждый месяц: если он больше, "
               "разница и убыток месяца переносятся в расходы следующих месяцев (ст. 9 Закона 17-ФЗ)."
               + (" У ООО не показан НДФЛ с дивидендов собственника." if m_form == "ООО" else ""))
    st.markdown("#### 🗓 Платёжный календарь: что, когда и сколько платить")
    pays = []
    for pay in monthly_payments(mp):
        yy, mm, dd = pay["date"]
        amount = pay["factor"] * sum(m_rows[i - 1][k] for k, i in pay["refs"])
        if round(amount, 2):
            pays.append({"Срок уплаты": f"{dd} {MONTHS_GEN[mm - 1]} {yy}", "Что платим": pay["what"],
                         "Сумма, ₽": amount, "_m": f"{MONTH_NAMES[mm - 1]} {yy}", "_k": (yy, mm)})
    if pays:
        pdf = pd.DataFrame(pays)
        by_month = (pdf.groupby(["_k", "_m"], sort=True)["Сумма, ₽"].sum().reset_index()
                    .rename(columns={"_m": "Месяц платежа", "Сумма, ₽": "Всего заплатить, ₽"}))
        fmt_rub = lambda v: f"{v:,.2f}".replace(",", " ").replace(".", ",")
        pc1, pc2 = st.columns([3, 2])
        pc1.dataframe(pdf[["Срок уплаты", "Что платим", "Сумма, ₽"]].style.format({"Сумма, ₽": fmt_rub}),
                      hide_index=True, width="stretch")
        pc2.dataframe(by_month[["Месяц платежа", "Всего заплатить, ₽"]].style.format({"Всего заплатить, ₽": fmt_rub}),
                      hide_index=True, width="stretch")
        pc2.markdown(f"**Всего за год: {rub(pdf['Сумма, ₽'].sum())}** — это налоговая нагрузка.")
        if MONTHLY_REGIMES[m_regime] == "УСН Д":
            st.caption("Аванс УСН в календаре уже уменьшен на взносы: платите ровно эту сумму. Чтобы уменьшить "
                       "аванс на взносы за сотрудников, их нужно уплатить в том же квартале. Фиксированные взносы "
                       "ИП и 1% уменьшают налог года, за который начислены, даже если уплачены позже: фиксированные — "
                       "до 28 декабря (удобно частями поквартально), 1% — до 1 июля следующего года.")
    st.download_button("📥 Скачать помесячный расчёт в Excel (с формулами)", monthly_xlsx(mp, m_rows),
                       file_name=f"Расчёт по месяцам — {m_form} {m_regime}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

with tab_detail:
    names = [r["Название"] for r in rows]
    default = names.index(best["Название"]) if best else 0
    pick = st.selectbox("Режим", names, index=default)
    r = next(x for x in rows if x["Название"] == pick)
    if not r["Доступен"]:
        st.error("Режим недоступен: " + "; ".join(r["Причины"]))
    st.markdown("Расчёт по шагам на ваших цифрах: откуда берётся каждое число и на что умножается. "
                "**Салатовым** выделены суммы, которые складываются в налоговую нагрузку.")
    st.markdown(steps_html(r["Шаги"]), unsafe_allow_html=True)
    parts = {k: r[k] for k in COMPONENTS if r[k]}
    if parts:
        st.bar_chart(pd.Series(parts, name="₽"), horizontal=True)

with tab_warn:
    for level, text in warnings(p, best):
        getattr(st, level)(text)

with tab_about:
    st.markdown(f"""
**Что заложено в расчёт ({CALC_YEAR} год)**
- Взносы ИП за себя: {rub(IP_FIXED)} + 1% с дохода свыше {rub(IP_1PCT_THRESHOLD)}, но не больше {rub(IP_1PCT_CAP)}.
  На УСН «Доходы» 1% считается с дохода, на УСН «Д−Р» и ОСНО — с дохода за вычетом расходов.
- УСН «Доходы»: ИП без сотрудников уменьшает налог на свои взносы полностью, с сотрудниками и ООО — не более чем на 50%.
- УСН «Д−Р»: минимальный налог 1% от дохода.
- НДС на УСН: освобождение, если доход за прошлый год и выручка этого года не больше {rub(USN_VAT_FREE)}
  (п. 1 ст. 145 НК; 228-ФЗ от 04.07.2026: 20 млн ₽ в 2026–2029 годах, 15 млн ₽ в 2030, 10 млн ₽ с 2031); далее 5% до {rub(USN_VAT5_LIMIT)}, 7% до {rub(USN_LIMIT)} (без вычетов) или 22% с вычетами.
- НДФЛ ИП на ОСНО: 13% / 15% / 18% / 20% / 22% с порогами 2,4 / 5 / 20 / 50 млн ₽.
- ООО: налог на прибыль 25%, вся чистая прибыль выплачивается дивидендами, НДФЛ 13% до 2,4 млн ₽ и 15% сверх.
- Взносы за сотрудников: 30% до {rub(INS_BASE)} на человека и 15,1% сверх, плюс 0,2% «на травматизм».
- АУСН: 8% или 20% (минимум 3% от дохода), без взносов за сотрудников и за себя.
- НДФЛ сотрудников удерживается из их зарплаты и в нагрузку бизнеса не входит.
- Патент (только ИП, совмещение с УСН): налог 6% от потенциального дохода по закону субъекта на 12 месяцев.
  Лимит выручки по УСН и патенту вместе — {rub(PSN_LIMITS[2026])} в 2026 году, {rub(PSN_LIMITS[2027])} в 2027,
  {rub(PSN_LIMITS[2028])} с 2028 года, проверяется за прошлый год и с начала текущего; на патенте не больше
  {PSN_STAFF} сотрудников. Взнос 1% считается с потенциального дохода по патенту плюс доход по УСН.
  Взносы ИП за себя делятся между патентом и УСН пропорционально выручке, расходы — тоже.
  Патент уменьшается на взносы полностью, если на нём нет сотрудников, иначе — не больше чем на 50%.
  Налог по патенту НДС не облагается, освобождение от НДС на УСН — по выручке обоих режимов.
- Общепит (подп. 38 п. 3 ст. 149 НК): условия по итогам прошлого года — доходы не больше {rub(FOOD_LIMIT)},
  доля общепита не меньше {FOOD_SHARE}%, среднемесячные выплаты работникам (выплаты по трудовым договорам ÷
  среднесписочная численность ÷ месяцы) не ниже средней по классу 56 ОКВЭД в регионе. В год создания условия
  не проверяются. Послабление 104-ФЗ: с апреля по декабрь 2026 года без условия о зарплате, если освобождение
  по ст. 145 на УСН или ПСН утрачены с 01.01.2026 и доход за 2025 год не больше {rub(FOOD_SOFT_LIMIT)}.
  Освобождается доля выручки от общепита; входной НДС к вычету — в доле облагаемой выручки, остальной — в расходах.
  Выручка считается равномерной по месяцам.

**Почему цифры могут не совпасть с ручным расчётом в Excel**
- ИП на ОСНО: НДФЛ считается по прогрессивной шкале 13 / 15 / 18 / 20 / 22%, а не ровно 18% со всей прибыли.
- ООО: в нагрузку входит НДФЛ с дивидендов — собственник забирает прибыль только после этого налога.
  Поэтому показаны обе цифры: чистая прибыль компании и чистая прибыль собственнику.
- Взносы ИП за себя: {rub(IP_FIXED)} + 1% с суммы свыше {rub(IP_1PCT_THRESHOLD)}. {rub(IP_1PCT_CAP)} — это потолок
  только для 1%, а не сумма взносов.
- Уменьшение налога на взносы не бывает отрицательным: налог уменьшается на взносы, но не больше лимита (100% или 50%).

**Чего калькулятор не учитывает:** зарплату собственника ООО вместо дивидендов, патент вместе с ОСНО,
патент на часть года, торговый сбор,
имущественные налоги, региональные льготы кроме ставки УСН, освобождение от НДС по ст. 145 НК РФ на ОСНО.
""")
