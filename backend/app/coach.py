"""AI coach: the numbers are computed here, the language model only judges and phrases them.

`analyze` turns the last weeks of weight, intake, Garmin burn, steps and training into plain numbers and,
when it makes sense, a proposed daily kcal target (also computed here, with hard limits). `phrase` hands those
numbers (nothing else: no names, no free text) to the model and gets a short German text back. Without a key or
when the call fails, `fallback_text` words the same numbers from templates, so the coach never shows nothing.
Nothing is changed by the coach itself: the user applies a proposal with `POST /api/coach/apply`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import date, timedelta

from pydantic import BaseModel, Field
from sqlmodel import Session

from . import crud, nutrition

log = logging.getLogger(__name__)
MODEL = os.getenv("FITAPP_COACH_MODEL", "gpt-4o")

WINDOW_DAYS = 21          # weeks looked at
MIN_LOGGED_DAYS = 10      # complete days with intake and a Garmin total before the real burn means anything
PLATEAU_KG_WEEK = 0.1     # |trend| below this counts as flat
PLATEAU_MIN_DEFICIT = 150  # kcal/day of logged deficit that should have moved the scale
FAST_PCT_WEEK = 1.0       # losing more than this % of body weight per week is too fast
SLOW_PCT_WEEK = 0.5       # aim for this when losing
MIN_KCAL = 1500           # never propose a target below this
MAX_DEFICIT = 600
MIN_CHANGE = 100          # smaller changes to the target are not worth proposing
GAIN_SURPLUS = 250
TARGET_MIN, TARGET_MAX = 1200, 6000   # accepted by POST /coach/apply


def _round50(x: float) -> int:
    return int(round(x / 50) * 50)


def analyze(session: Session, today: date) -> dict:
    """Numbers only. `status` is one of not_enough_data, no_target, on_track, plateau, too_fast, wrong_direction."""
    rows = crud.day_summaries(session, today - timedelta(days=WINDOW_DAYS), today)
    complete = rows[:-1]   # today is not over
    goals = crud.get_goals(session)
    target = goals.target_weight_kg if goals else None

    weights = [(r.day, r.weight_kg) for r in rows if r.weight_kg]
    recent = [w for d, w in weights if (today - d).days < 7]
    current = round(sum(recent) / len(recent), 1) if recent else crud.latest_weight(session)
    slope = crud._slope_per_day(weights)
    trend = None if slope is None else slope * 7   # kg per week

    logged = [r for r in complete if r.balance is not None]
    n = len(logged)
    avg_in = sum(r.kcal_in for r in logged) / n if n else None
    avg_garmin = sum(r.kcal_garmin for r in logged) / n if n else None
    avg_balance = avg_in - avg_garmin if n else None
    steps = [r.steps for r in complete if r.steps]

    # Real burn: what was eaten minus what the scale says was stored (or lost) per day.
    real_burn = None
    if n >= MIN_LOGGED_DAYS and slope is not None:
        real_burn = avg_in - slope * crud.KCAL_PER_KG

    to_go = round(current - target, 1) if current and target else None   # positive = weight to lose
    pct_week = trend / current * 100 if trend is not None and current else None

    status = "not_enough_data"
    if n >= MIN_LOGGED_DAYS and trend is not None:
        if to_go is None or abs(to_go) < 0.5:
            status = "no_target"
        elif to_go > 0:
            if pct_week < -FAST_PCT_WEEK:
                status = "too_fast"
            elif trend > PLATEAU_KG_WEEK:
                status = "wrong_direction"
            elif abs(trend) <= PLATEAU_KG_WEEK and avg_balance <= -PLATEAU_MIN_DEFICIT:
                status = "plateau"
            else:
                status = "on_track"
        else:
            status = "on_track" if trend > 0 else "wrong_direction"

    current_kcal = goals.kcal_target if goals else None
    proposal = None
    base = real_burn if real_burn is not None else None
    if base and current_kcal and status in ("plateau", "too_fast", "wrong_direction", "on_track") and to_go:
        if to_go > 0:
            deficit = min(MAX_DEFICIT, max(300, current * SLOW_PCT_WEEK / 100 * crud.KCAL_PER_KG / 7))
            kcal = max(MIN_KCAL, _round50(base - deficit))
        else:
            kcal = _round50(base + GAIN_SURPLUS)
        if abs(kcal - current_kcal) >= MIN_CHANGE and status != "on_track":
            proposal = {"kcal_target": kcal, "current_kcal_target": round(current_kcal),
                        "assumed_burn_kcal": round(base)}

    ms = crud.measurement_summary(session, today)["sites"]
    comp = crud.body_composition(session, today - timedelta(days=WINDOW_DAYS), today)
    muscle = [c.muscle_mass_kg for c in comp if c.muscle_mass_kg]
    return {
        "status": status,
        "days_window": WINDOW_DAYS,
        "logged_days": n,
        "weigh_ins": len(weights),
        "weight_kg": current,
        "target_weight_kg": target,
        "to_go_kg": to_go,
        "trend_kg_per_week": None if trend is None else round(trend, 2) + 0.0,
        "avg_intake_kcal": None if avg_in is None else round(avg_in),
        "avg_garmin_kcal": None if avg_garmin is None else round(avg_garmin),
        "avg_balance_kcal": None if avg_balance is None else round(avg_balance),
        "real_burn_kcal": None if real_burn is None else round(real_burn),
        "garmin_vs_real_kcal": None if real_burn is None else round(avg_garmin - real_burn),
        "avg_steps": round(sum(steps) / len(steps)) if steps else None,
        "workouts_14d": len(crud.list_workouts(session, today - timedelta(days=13), today)),
        "waist_change_cm": ms["waist_cm"]["change"] if ms.get("waist_cm") else None,
        "muscle_change_kg": round(muscle[-1] - muscle[0], 1) if len(muscle) >= 2 else None,
        "kcal_target": None if current_kcal is None else round(current_kcal),
        "proposal": proposal,
    }


class CoachText(BaseModel):
    headline: str = Field(description="Two sentences at most, for a small card: what the numbers say")
    details: str = Field(description="Three or four sentences: why, with the given numbers")
    suggestion: str = Field(description="One or two sentences on the proposal; empty if there is none")


PROMPT = (
    "You are the coach of a fitness app for fat loss and muscle gain with calisthenics and CrossFit. "
    "You get numbers that the app computed; never compute or invent numbers, use only the given ones and round "
    "sensibly. Explain in German, du-form, calm and concrete, no medical claims, no moralising. "
    "status: plateau = weight flat although the logged deficit should have moved it, so either the intake log is "
    "incomplete or the real burn is lower than Garmin's total (garmin_vs_real_kcal). too_fast = losing faster than "
    "is sustainable, protect muscle and avoid burnout. wrong_direction = weight moves away from the target. "
    "on_track = nothing to change. not_enough_data / no_target: say what is missing. "
    "If proposal is given, suggestion explains exactly that kcal_target (do not name another value). "
    "A waist that shrinks or muscle mass that rises can explain a flat scale; mention it when given. "
    "Do not recommend supplements or extreme measures."
)

_cache: dict[str, CoachText] = {}


def phrase(facts: dict) -> CoachText | None:
    """Ask the model to word the facts. Cached per facts; None when there is no key or the call fails."""
    key = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
    if key in _cache:
        return _cache[key]
    kwargs = dict(model=MODEL, response_format=CoachText,
                  messages=[{"role": "system", "content": PROMPT},
                            {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}])
    try:
        text = nutrition._openai().beta.chat.completions.parse(**kwargs, temperature=0.3).choices[0].message.parsed
    except Exception as e:
        if getattr(e, "status_code", None) == 400:   # models that reject temperature
            try:
                text = nutrition._openai().beta.chat.completions.parse(**kwargs).choices[0].message.parsed
            except Exception as e2:
                log.warning("coach text failed: %s", type(e2).__name__)
                return None
        else:
            log.warning("coach text failed: %s", type(e).__name__)
            return None
    if text is None:
        return None
    if len(_cache) >= 100:
        _cache.clear()
    _cache[key] = text
    return text


def _de(x: float, d: int = 0) -> str:
    return f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def fallback_text(f: dict) -> CoachText:
    """The same numbers in fixed sentences, for when the model is not available."""
    s = f["status"]
    if s == "not_enough_data":
        return CoachText(headline="Noch zu wenig Daten für eine Einschätzung.", suggestion="",
                         details=f"Ich brauche etwa {MIN_LOGGED_DAYS} Tage mit Essen und Garmin-Verbrauch und "
                                 f"Wiegungen über mindestens eine Woche. Bisher: {f['logged_days']} Tage, "
                                 f"{f['weigh_ins']} Wiegungen.")
    t = f["trend_kg_per_week"]
    head = {"no_target": "Setze ein Zielgewicht in den Settings, dann kann ich dir Vorschläge machen.",
            "on_track": f"Du liegst im Plan: Gewicht {_de(t, 2)} kg pro Woche.",
            "plateau": f"Gewicht seit {f['days_window'] // 7} Wochen flat, Bilanz im Schnitt {_de(f['avg_balance_kcal'])} kcal.",
            "too_fast": f"Du verlierst mit {_de(abs(t), 2)} kg pro Woche sehr schnell.",
            "wrong_direction": f"Das Gewicht geht mit {_de(t, 2)} kg pro Woche vom Ziel weg."}[s]
    det = f"Echter Verbrauch geschätzt: {_de(f['real_burn_kcal'])} kcal, Garmin sagt {_de(f['avg_garmin_kcal'])} kcal." \
        if f["real_burn_kcal"] else ""
    p = f["proposal"]
    return CoachText(headline=head, details=det,
                     suggestion="Das ist der geschätzte echte Verbrauch minus ein Defizit, das Muskeln schont." if p else "")
