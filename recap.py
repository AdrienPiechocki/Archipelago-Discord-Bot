"""Récapitulatif d'une partie : statistiques par slot et palmarès, à partir de ce que le bot connaît."""
from dataclasses import dataclass
from typing import Optional

TRAP = 0b100  # drapeau Archipelago d'un item piège


@dataclass
class SlotStats:
    slot: str
    user_id: int
    deaths: int = 0
    hints: int = 0  # hints sur des items destinés à ce slot
    # le reste vient du serveur Archipelago ; None : le bot n'a pas pu se connecter à ce slot
    checked: Optional[int] = None  # hors release/collect
    total: Optional[int] = None
    goal: bool = False
    received: int = 0  # items reçus, trouvés en jouant (hors inventaire de départ, triche, release et collect)
    from_others: int = 0
    given: int = 0  # items trouvés dans ce monde et reçus par un autre slot lié
    traps: int = 0

    @property
    def known(self) -> bool:
        return self.checked is not None


def collect(links: list[tuple[int, str]], conns: dict, deaths: dict[str, int],
            hints: list[tuple[str, str, bool]], auto: set[tuple[str, int]] = frozenset()) -> list[SlotStats]:
    """links : [(user_id, slot)] ; conns : {slot: SlotConnection} ; hints : [(receveur, possesseur, trouvé)] ;
    auto : {(slot du monde, location)} cochées par release/collect, qui ne comptent pas."""
    stats = {slot: SlotStats(slot, uid, deaths=deaths.get(slot, 0), hints=sum(h[0] == slot for h in hints))
             for uid, slot in links}
    for slot, s in stats.items():
        conn = conns.get(slot)
        if conn is None or not conn.has_stats:
            continue
        s.checked = sum((slot, loc) not in auto for loc in conn.checked)
        s.total, s.goal = conn.location_count, conn.goal
        for item in conn.received_items:
            finder = conn.slot_names.get(item["player"])
            if item["location"] <= 0 or (finder, item["location"]) in auto:
                continue
            s.received += 1
            s.traps += bool(item.get("flags", 0) & TRAP)
            if item["player"] != conn.my_slot:
                s.from_others += 1
                giver = stats.get(finder)
                if giver:
                    giver.given += 1
    return list(stats.values())


AWARDS = [  # (titre, attribut, unité)
    ("💀 Abonné au cimetière", "deaths", "mort(s)"),
    ("🎁 Cœur sur la main", "given", "objet(s) offert(s) aux autres"),
    ("📬 Enfant gâté", "from_others", "objet(s) reçu(s) des autres"),
    ("🪤 Aimant à pièges", "traps", "piège(s) reçu(s)"),
    ("🙋 Roi de l'indice", "hints", "hint(s)"),
]


def _percent(part: int, whole: int) -> int:
    return part * 100 // whole if whole else 0


def format_recap(stats: list[SlotStats], deaths: dict[str, int], hints: list[tuple[str, str, bool]],
                 since: Optional[float] = None) -> list[str]:
    """Lignes du récapitulatif. deaths : {slot: morts}, y compris les slots non liés."""
    known = [s for s in stats if s.known]
    lines = ["# 🏁 Récapitulatif de la partie"]
    if since:
        lines.append(f"Partie suivie depuis <t:{int(since)}:f>")
    if known:
        checked, total = sum(s.checked for s in known), sum(s.total for s in known)
        lines.append(f"✅ Locations : **{checked}/{total}** ({_percent(checked, total)} %, hors release/collect)")
        lines.append(f"🏆 Objectifs atteints : **{sum(s.goal for s in known)}/{len(known)}**")
    lines.append(f"💀 Morts : **{sum(deaths.values())}**")
    lines.append(f"💡 Hints : **{len(hints)}**, dont {sum(h[2] for h in hints)} trouvé(s)")

    awards = []
    for title, attr, unit in AWARDS:
        best = max((getattr(s, attr) for s in stats), default=0)
        if best:
            winners = ", ".join(f"<@{s.user_id}> ({s.slot})" for s in stats if getattr(s, attr) == best)
            awards.append(f"{title} : {winners} — {best} {unit}")
    if awards:
        lines += ["", "## 🎖️ Palmarès", *awards]

    if deaths:
        owners = {s.slot: s.user_id for s in stats}
        lines += ["", "## ☠️ Morts par DeathLink"]
        for slot, count in sorted(deaths.items(), key=lambda d: (-d[1], d[0].lower())):
            owner = f" (<@{owners[slot]}>)" if slot in owners else ""
            lines.append(f"• **{slot}**{owner} : {count} mort(s)")

    lines += ["", "## 📊 Par slot"]
    for s in sorted(stats, key=lambda s: (-_percent(s.checked or 0, s.total or 0), s.slot.lower())):
        parts = []
        if s.known:
            parts += [f"{s.checked}/{s.total} locations ({_percent(s.checked, s.total)} %)",
                      f"{s.received} objets reçus"]
        else:
            parts.append("progression indisponible")
        parts += [f"{s.deaths} mort(s)", f"{s.hints} hint(s)"]
        lines.append(f"{'🏆' if s.goal else '▫️'} **{s.slot}** (<@{s.user_id}>) : " + " · ".join(parts))
    return lines


def split_messages(lines: list[str], limit: int = 1900) -> list[str]:
    """Regroupe les lignes en messages qui tiennent dans la limite de Discord."""
    messages = [""]
    for line in lines:
        line = line[:limit]
        if messages[-1] and len(messages[-1]) + len(line) + 1 > limit:
            messages.append(line)
        else:
            messages[-1] = f"{messages[-1]}\n{line}" if messages[-1] else line
    return messages
