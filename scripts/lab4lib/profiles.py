PROFILES = ("ramp", "stress", "steady", "steady-errors10", "steady-errors20")
RUN_PROFILES = (*PROFILES, "ramp-linear", "lab6-remaining")


def remaining_plan(normal, stress, steps):
    normal = 64 if normal is None else normal
    stress = 256 if stress is None else stress
    steps = [16, 64, 128] if steps is None else steps
    if not 1 <= normal < stress <= 512 or not steps or steps != sorted(set(steps)) or any(not 1 <= n <= 512 for n in steps):
        raise ValueError("Нужны 1 <= normal < stress <= 512 и возрастающие ступени 1..512.")
    phases = []
    def add(name, kind, seconds, target):
        start = phases[-1]["end"] if phases else 0
        previous = phases[-1]["target"] if phases else normal
        phases.append(dict(name=name, kind=kind, seconds=seconds, start=start,
                           end=start + seconds, from_vus=previous, target=target))
    add("warmup", "warmup", 8, normal)
    add("steady-errors10", "measure", 12, normal)
    add("steady-errors20", "measure", 12, normal)
    for index, target in enumerate(steps):
        add(f"ramp-rise-{index}", "transition", 2, target)
        add(f"ramp-step-{target}", "measure", 8, target)
    add("stress-baseline", "baseline", 6, normal)
    add("stress-rise", "transition", 3, stress)
    add("stress-overload", "overload", 8, stress)
    add("stress-fall", "transition", 3, normal)
    add("stress-recovery", "recovery", 6, normal)
    return dict(version=1, profile="lab6-remaining", repeat=1, validation_only=False,
                start_vus=normal, max_vus=max(stress, *steps, normal), normal=normal, stress=stress,
                steps=steps, error_percent=0, pause_scale=1, seed=20261124, grace_seconds=5,
                duration_seconds=phases[-1]["end"], phases=phases)


def plan(profile, repeat=1, normal=None, stress=None, steps=None, validation=False,
         start_vus=None, end_vus=None, duration=None, measure_seconds=None,
         warmup_seconds=None, grace_seconds=None):
    if profile == "lab6-remaining":
        if repeat != 1 or validation or any(v is not None for v in (start_vus, end_vus, duration, measure_seconds, warmup_seconds, grace_seconds)):
            raise ValueError("Короткий пакет использует фиксированное расписание.")
        return remaining_plan(normal, stress, steps)
    if profile not in RUN_PROFILES or repeat not in (1, 2):
        raise ValueError("Укажите известный PROFILE и REPEAT=1 или 2.")
    short_options = (measure_seconds, warmup_seconds, grace_seconds)
    if any(v is not None for v in short_options):
        if profile not in PROFILES or validation or any(not isinstance(v, int) or v < 1 for v in short_options):
            raise ValueError("Нужны три положительные длительности.")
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
    add("warmup", "warmup", 2 if validation else (warmup_seconds or 30), start_vus)
    if profile == "ramp":
        for index, target in enumerate(steps):
            if index:
                add(f"rise_{steps[index-1]}_{target}", "transition", 2 if validation else (5 if measure_seconds else 10), target)
            seconds = ((measure_seconds - 5 * (len(steps) - 1)) // len(steps) +
                       (1 if index < (measure_seconds - 5 * (len(steps) - 1)) % len(steps) else 0)) if measure_seconds else 60
            if seconds < 1:
                raise ValueError("Слишком много ступеней для времени измерения.")
            add(f"step_{target}", "measure", 4 if validation else seconds, target)
    elif profile == "stress":
        if measure_seconds and measure_seconds < 52:
            raise ValueError("Для stress нужно не менее 52 секунд.")
        add("baseline", "baseline", 4 if validation else (30 if measure_seconds else 60), normal)
        add("rise", "transition", 2 if validation else (10 if measure_seconds else 15), stress)
        add("overload", "overload", 4 if validation else ((measure_seconds-50)//2 if measure_seconds else 90), stress)
        add("fall", "transition", 2 if validation else (10 if measure_seconds else 15), normal)
        add("recovery", "recovery", 6 if validation else (measure_seconds-50-(measure_seconds-50)//2 if measure_seconds else 180), normal)
    else:
        add("measure", "measure", 10 if validation else (measure_seconds or 600), normal)
    return {"version": 1, "profile": profile, "repeat": repeat, "validation_only": validation,
            "start_vus": start_vus, "max_vus": max(p["target"] for p in phases),
            "normal": normal, "stress": stress, "steps": steps if profile == "ramp" else None,
            "error_percent": 10 if profile.endswith("10") else 20 if profile.endswith("20") else 0,
            "pause_scale": 0.05 if validation else 1, "seed": 20261124,
            "grace_seconds": grace_seconds or 40, "duration_seconds": phases[-1]["end"], "phases": phases}


def phase_at(schedule, elapsed):
    return next((p for p in schedule["phases"] if p["start"] <= elapsed < p["end"]), None)
