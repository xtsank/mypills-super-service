PROFILES = ("ramp", "stress", "steady", "steady-errors10", "steady-errors20")
RUN_PROFILES = (*PROFILES, "ramp-linear")


def plan(profile, repeat=1, normal=None, stress=None, steps=None, validation=False,
         start_vus=None, end_vus=None, duration=None):
    if profile not in RUN_PROFILES or repeat not in (1, 2):
        raise ValueError("Укажите известный PROFILE и REPEAT=1 или 2.")
    if profile == "ramp-linear":
        if validation or normal is not None or stress is not None or steps is not None:
            raise ValueError("ramp-linear использует только --start-vus, --end-vus и --duration.")
        start_vus = 1000 if start_vus is None else start_vus
        end_vus = 2000 if end_vus is None else end_vus
        duration = 30 if duration is None else duration
        if (not all(isinstance(v, int) for v in (start_vus, end_vus, duration))
                or not 1 <= start_vus < end_vus <= 2000 or duration < 1):
            raise ValueError("Нужно 1 <= start-vus < end-vus <= 2000 и duration >= 1 с.")
        return {"version": 1, "profile": profile, "repeat": repeat, "validation_only": False,
                "start_vus": start_vus, "max_vus": end_vus, "normal": None, "stress": None,
                "steps": None, "error_percent": 0, "pause_scale": 1, "seed": 20261124,
                "grace_seconds": 0, "duration_seconds": duration,
                "phases": [{"name": "linear_rise", "kind": "measure", "start": 0,
                            "end": duration, "seconds": duration, "from_vus": start_vus,
                            "target": end_vus}]}
    if any(v is not None for v in (start_vus, end_vus, duration)):
        raise ValueError("--start-vus, --end-vus и --duration доступны только для ramp-linear.")
    if validation:
        if (normal not in (None, 1)) or (stress not in (None, 2)) or steps:
            raise ValueError("Validation использует только 1–2 VU без пользовательских уровней.")
        normal, stress, steps = 1, 2, [1, 2]
    else:
        steps = steps or [1, 4, 8, 16, 32, 64, 128]
    if steps != sorted(set(steps)) or any(not 1 <= v <= 512 for v in steps):
        raise ValueError("Ступени должны возрастать без повторов в диапазоне 1..512.")
    if profile != "ramp" and (normal is None or not 1 <= normal <= 512):
        raise ValueError("Для этого профиля нужен Nnormal из двух ramp либо --normal.")
    if profile == "stress" and (stress is None or not normal < stress <= 512):
        raise ValueError("Для stress нужен Nnormal < Nstress <= 512.")
    phases = []

    def add(name, kind, seconds, target):
        start = phases[-1]["end"] if phases else 0
        previous = phases[-1]["target"] if phases else (steps[0] if profile == "ramp" else normal)
        phases.append({"name": name, "kind": kind, "start": start, "end": start + seconds,
                       "seconds": seconds, "from_vus": previous, "target": target})

    start_vus = steps[0] if profile == "ramp" else normal
    add("warmup", "warmup", 2 if validation else 30, start_vus)
    if profile == "ramp":
        for index, target in enumerate(steps):
            if index:
                add(f"rise_{steps[index-1]}_{target}", "transition", 2 if validation else 10, target)
            add(f"step_{target}", "measure", 4 if validation else 60, target)
    elif profile == "stress":
        add("baseline", "baseline", 4 if validation else 60, normal)
        add("rise", "transition", 2 if validation else 15, stress)
        add("overload", "overload", 4 if validation else 90, stress)
        add("fall", "transition", 2 if validation else 15, normal)
        add("recovery", "recovery", 6 if validation else 180, normal)
    else:
        add("measure", "measure", 10 if validation else 600, normal)
    return {"version": 1, "profile": profile, "repeat": repeat, "validation_only": validation,
            "start_vus": start_vus, "max_vus": max(p["target"] for p in phases),
            "normal": normal, "stress": stress, "steps": steps if profile == "ramp" else None,
            "error_percent": 10 if profile.endswith("10") else 20 if profile.endswith("20") else 0,
            "pause_scale": 0.05 if validation else 1, "seed": 20261124,
            "grace_seconds": 40, "duration_seconds": phases[-1]["end"], "phases": phases}


def phase_at(schedule, elapsed):
    return next((p for p in schedule["phases"] if p["start"] <= elapsed < p["end"]), None)
