"""Aggregate and publish the bounded D04 development experiment."""
from collections import defaultdict
from html import escape
import itertools

import numpy as np

from d04_window_grid import (
    BASE_COMMIT, CONTROLS, DSP_COMMIT, HORIZONS, LEFT, METRICS, RIGHT, ROOT, SEALS,
    bind, duration_ms, points, read_profiles, replay, require, save, sha,
)

GRID = tuple(itertools.product(HORIZONS, LEFT, RIGHT))
LABELS = CONTROLS + tuple(f"H{h}-L{left}-E{right}" for h, left, right in GRID)
QUANTILES = (50, 90, 95, 99, 100)


def summaries(values, baseline):
    matched = np.isfinite(values[:, 0])
    historical = np.isfinite(baseline[:, 0])
    common = matched & historical
    result = dict(matched=int(matched.sum()), common=int(common.sum()),
                  losses=int((historical & ~matched).sum()),
                  gains=int((matched & ~historical).sum()))
    if not common.any():
        return dict(result, means=[None]*4, delta=[None]*4, percentiles=[[]]*4,
                    worse=[0]*4)
    current = values[common]
    delta = current - baseline[common]
    result.update(means=current.mean(axis=0).tolist(), delta=delta.mean(axis=0).tolist(),
                  percentiles=np.percentile(current, QUANTILES, axis=0).T.tolist(),
                  worse=((delta * [1, 1, -1, -1]) > 1e-12).sum(axis=0).tolist())
    return result


def rank(row):
    return (row["losses"], max(0, row["neg_delta"]),
            sum(max(0., -v) for v in row["delta"][2:] if v is not None),
            row["means"][1] if row["means"][1] is not None else float("inf"),
            row["means"][0] if row["means"][0] is not None else float("inf"),
            row["label"])


def comparisons(values, negative):
    rows = []
    for i, label in enumerate(LABELS):
        neg = negative[i]
        row = summaries(values[i], values[0])
        row.update(label=label, negatives=len(neg), negative_ms=float(sum(neg)),
                   neg_delta=len(neg)-len(negative[0]),
                   negative_percentiles=np.percentile(neg, QUANTILES).tolist() if neg else [],
                   evaluation_errors=0)
        row["admissible"] = bool(row["common"] and not row["losses"] and row["neg_delta"] <= 0
                                 and min(row["delta"][2:]) >= -1e-12)
        row["controls"] = {label: summaries(values[i], values[j])
                           for j, label in enumerate(CONTROLS[1:], 1)}
        rows.append(row)
    eligible = sorted((r for r in rows[3:] if r["admissible"]), key=rank)
    pareto = [r for r in eligible if not any(
        all(a <= b for a, b in zip(s["means"][:2], r["means"][:2])) and
        any(a < b for a, b in zip(s["means"][:2], r["means"][:2]))
        for s in eligible)]
    finalists = eligible[:5] or sorted(rows[3:], key=rank)[:5]
    return rows, eligible, pareto, finalists


def score(records, status):
    from bat_analysis import asymmetric_endpoints
    from laboratory.chirp_scores import _curve, _evidence_peak, score_pair

    refs = [r for block, *_ in records for r in block]
    values = np.full((len(LABELS), len(refs), 4), np.nan)
    negative = [[] for _ in LABELS]
    offset = 0
    status("scoring", 0, len(records))
    for n, (references, slots, is_negative, controls, paths) in enumerate(records, 1):
        for curves in controls.values():
            if is_negative:
                for j, curve in enumerate(curves):
                    if curve is not None:
                        negative[j].append(duration_ms(curve))
        prepared = []
        for ref in references:
            manual = ref["manual_points"]
            peak = _evidence_peak(ref.get("evidence_samples"), *_curve(manual))
            aid = slots.get(str(ref["manual_id"]))
            prepared.append((aid, manual, peak, {}))
        index_by_candidate = {aid: j for j, (aid, *_) in enumerate(prepared) if aid}

        def measure(i, j, curve):
            if curve is None:
                return
            _, manual, peak, cached = prepared[j]
            key = tuple(map(tuple, curve))
            if key not in cached:
                metrics = score_pair(manual, curve, peak=peak)
                cached[key] = [metrics[field] for field in METRICS]
            values[i, offset + j] = cached[key]

        for j, (aid, *_) in enumerate(prepared):
            if aid:
                for i, curve in enumerate(controls[aid]):
                    measure(i, j, curve)
        for h, path in enumerate(paths):
            profiles = dict(read_profiles(path))
            targets = controls if is_negative else index_by_candidate
            for aid in targets:
                if aid not in profiles:
                    continue
                for k, (left, right) in enumerate(itertools.product(LEFT, RIGHT)):
                    i = len(CONTROLS) + h * len(LEFT) * len(RIGHT) + k
                    curve, _ = replay(asymmetric_endpoints, profiles[aid], left, right)
                    if curve is None:
                        continue
                    xy = points(curve)
                    if is_negative:
                        negative[i].append(duration_ms(xy))
                    else:
                        measure(i, index_by_candidate[aid], xy)
        offset += len(references)
        status("scoring", n, len(records))
    require(offset == 795, "Incomplete A02 scoring")
    return refs, values, negative


def strata(refs, values, finalists):
    sessions = defaultdict(list)
    harmonics = defaultdict(list)
    for j, ref in enumerate(refs):
        sessions[ref["session_id"]].append(j)
        order = ref.get("harmonic_order")
        require(order in (None, 1, 2, 3), "Unexpected harmonic order")
        confidence = {"candidate": "candidat", "human_reviewed": "revu",
                      "unknown": "inconnu"}.get(ref.get("harmonic_confidence"), "non renseigné")
        order_label = f"Ordre {order}" if order is not None else "Ordre non renseigné"
        harmonics[f"{order_label} · {confidence}"].append(j)
    rng = np.random.default_rng(406)
    draws = rng.integers(len(sessions), size=(2000, len(sessions)))
    output = {}
    for row in finalists:
        label = row["label"]
        v = values[LABELS.index(label)]
        session_scores = [summaries(v[j], values[0, j]) for j in sessions.values()]
        supported = [r for r in session_scores if r["common"]]
        deltas = np.asarray([r["delta"] for r in session_scores], dtype=float)
        counts = np.asarray([r["common"] for r in session_scores])
        weighted = np.nan_to_num(deltas) * counts[:, None]
        n = counts[draws].sum(axis=1)
        boot = weighted[draws].sum(axis=1)[n > 0] / n[n > 0, None]
        output[label] = dict(
            harmonic={k: summaries(v[j], values[0, j]) for k, j in sorted(harmonics.items())},
            sessions=len(sessions), supported_sessions=len(supported),
            sessions_with_losses=sum(r["losses"] > 0 for r in session_scores),
            session_range=np.percentile([r["delta"] for r in supported], [0, 50, 100],
                                        axis=0).T.tolist() if supported else [],
            bootstrap=np.percentile(boot, [2.5, 97.5], axis=0).T.tolist() if len(boot) else [],
        )
    return output


def configuration(label):
    if label in CONTROLS:
        return dict(configuration_id=label)
    h, left, right = GRID[LABELS.index(label)-3]
    return dict(configuration_id=label, detector_version=DSP_COMMIT, parameters=dict(
        right_lookahead_frames=h, experimental_left_snr_db=left,
        experimental_right_evidence_pct=right))


def export_cases(args, records, exchange, finalists, refs, values):
    from bat_analysis import asymmetric_endpoints
    from laboratory.chirp_scores import export_exchange

    reader = bind("d04_a02_reader", args.reader)
    labels = [r["label"] for r in finalists]
    worst = set()
    for label in labels:
        v, b = values[LABELS.index(label)], values[0]
        matched = np.isfinite(v[:, 0])
        historical = np.isfinite(b[:, 0])
        worst.update(np.flatnonzero(historical & ~matched)[:10].tolist())
        regressions = (v - b) * [1, 1, -1, -1]
        for column in regressions.T:
            eligible = np.flatnonzero(np.isfinite(column) & (column > 0))
            worst.update(sorted(eligible, key=lambda j: (-column[j], j))[:5])
    for name, indexes, selected in (
        ("finalists", range(len(refs)), labels),
        ("worst-cases", sorted(worst), labels),
    ):
        if not indexes:
            continue
        include = {(refs[j]["wav_id"], str(refs[j]["manual_id"])) for j in indexes}
        configurations = [configuration(label) for label in (*CONTROLS, *selected)]
        associations = []
        for references, slots, is_negative, controls, paths in records:
            active = [r for r in references if (r["wav_id"], str(r["manual_id"])) in include]
            if not active:
                continue
            by_horizon = {}
            for label in selected:
                h, left, right = GRID[LABELS.index(label)-3]
                if h not in by_horizon:
                    by_horizon[h] = dict(read_profiles(paths[h-1]))
                profiles = by_horizon[h]
                for ref in active:
                    aid = slots.get(str(ref["manual_id"]))
                    profile = profiles.get(aid)
                    curve = points(replay(asymmetric_endpoints, profile, left, right)[0]) if profile else None
                    associations.append(association(ref, label, aid, curve))
            for ref in active:
                aid = slots.get(str(ref["manual_id"]))
                for label, curve in zip(CONTROLS, controls[aid] if aid else (None,)*3):
                    associations.append(association(ref, label, aid, curve))
        folder = args.output / name
        export_exchange(dict(source=exchange["source"], configurations=configurations,
                             references=[refs[j] for j in indexes], associations=associations), folder)
        readback = reader.ChirpScoreExchange(folder / "chirp_scores.csv")
        require(len(readback.rows) == len(indexes) * len(configurations), "Incomplete A02 import")


def association(ref, label, aid, curve):
    return dict(wav_id=ref["wav_id"], manual_id=str(ref["manual_id"]), configuration_id=label,
                auto_id=aid, auto_points=curve, match_status="matched" if curve is not None
                else "tracking_failed" if aid else "unmatched")


def number(value):
    if value is None:
        return "—"
    if isinstance(value, (int, np.integer)):
        return str(value)
    if isinstance(value, float):
        return f"{value:.4f}".replace(".", ",")
    return escape(str(value))


def table(headers, rows):
    head = "".join(f"<th scope=col>{escape(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{number(x)}</td>" for x in row) + "</tr>"
                   for row in rows)
    return f"<div class=scroll><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def detail(row):
    return (row["label"], "Oui" if row["admissible"] else "—", row["matched"], row["common"],
            row["losses"], row["gains"], *row["means"], *row["delta"],
            row["negatives"], row["negative_ms"], row["evaluation_errors"])


def percentile_table(rows):
    labels = ("Début", "Fin", "Couverture", "Suivi", "Durée nég. (ms)")
    return table(
        ("Configuration", "Mesure", "P50", "P90", "P95", "P99", "Max.", "Régressions"),
        ((r["label"], label, *(p or [None]*5), worse)
         for r in rows for label, p, worse in zip(
             labels, r["percentiles"]+[r["negative_percentiles"]], r["worse"]+[None])))


HEADERS = ("Configuration", "Admissible", "Appariés", "Communs", "Pertes", "Gains",
           "Début", "Fin", "Couverture", "Suivi", "Δ début", "Δ fin",
           "Δ couverture", "Δ suivi", "Pistes nég.", "Durée nég. (ms)", "Erreurs")


def heatmaps(rows):
    plots = []
    for h in HORIZONS:
        group = rows[3+(h-1)*36:3+h*36]
        for field, title in (("losses", "Pertes d’appariement"), ("end", "Δ fin")):
            def get(row):
                return row["delta"][1] if field == "end" else row[field]
            all_values = [get(r) for r in rows[3:] if get(r) is not None]
            lo, hi = min(all_values), max(all_values)
            cells = []
            for left, block in zip(LEFT, itertools.batched(group, 6)):
                trs = [f"<th scope=row>{left}</th>"]
                for row in block:
                    val = get(row)
                    ratio = ((val-lo)/(hi-lo)) if val is not None and hi != lo else 0.
                    trs.append(f'<td style="background:hsl({148-130*ratio:.1f} 55% 85%)" '
                               f'title="{row["label"]}">{number(val)}</td>')
                cells.append("<tr>" + "".join(trs) + "</tr>")
            columns = "".join(f"<th scope=col>{right} %</th>" for right in RIGHT)
            plots.append(f"<figure><figcaption>H{h} · {title}</figcaption><table><thead>"
                         f"<tr><th>dB</th>{columns}</tr></thead><tbody>{''.join(cells)}</tbody>"
                         "</table></figure>")
    return "<div class=plots>" + "".join(plots) + "</div>"


def render(rows, eligible, pareto, finalists, groups, seals, protocol_hash):
    report = ["""<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>D04 · Fenêtre et seuils asymétriques</title>
<style>
:root{color-scheme:light;font:16px/1.55 system-ui;color:#152a2a;background:#f7f8f5}
body{max-width:1420px;margin:auto;padding:clamp(1rem,4vw,3rem)}
h1{font-size:clamp(2rem,5vw,3.6rem);line-height:1.05;margin:.25em 0}h2{margin-top:2em}
.lead{max-width:76ch} nav a{margin-right:1.1em;color:#005d58} code{overflow-wrap:anywhere}
.scroll{overflow:auto;max-height:34rem;margin:1em 0}table{border-collapse:collapse;width:100%;
font-variant-numeric:tabular-nums;background:white;font-size:.83rem}
th,td{padding:.38rem .55rem;text-align:right;white-space:nowrap;border-bottom:1px solid #d9e3df}
thead th{position:sticky;top:0;background:#e2efe9}th:first-child,td:first-child{text-align:left}
.plots{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:1rem}
figure{margin:0;padding:.5rem;background:white}figcaption{font-weight:650;margin-bottom:.35rem}
summary{cursor:pointer;font-weight:650}details{margin:.8rem 0}
</style>
<header><p>D04 · Exploration sur le développement</p><h1>Fenêtre et seuils asymétriques</h1>
<p class=lead>288 configurations sur 396 enregistrements, dont 318 négatifs confirmés,
et 795 références manuelles. Les affectations au détecteur sont figées.
Les 1 679 candidats évalués incluent tous les candidats des négatifs.</p></header>
<nav><a href="#controles">Témoins</a><a href="#cartes">Cartes</a><a href="#grille">Grille</a>
<a href="#strates">Strates</a><a href="#protocole">Protocole</a></nav>"""]
    report.append(f"<h2>Résultat</h2><p><strong>{len(eligible)} / 288</strong> admissibles. "
                  f"Front de Pareto début/fin parmi les admissibles&nbsp;: {len(pareto)}. "
                  "Décision d’adoption laissée ouverte.</p>")
    title = "Finalistes admissibles" if eligible else "Configurations les plus proches des critères"
    report.append(f"<h3>{title}</h3>" + table(HEADERS, map(detail, finalists)))
    if pareto:
        report.append("<details><summary>Front de Pareto</summary>" +
                      table(HEADERS, map(detail, pareto)) + "</details>")
    report.append('<h2 id="controles">Témoins</h2>' + table(HEADERS, map(detail, rows[:3])))
    report.append("<details><summary>Percentiles des témoins</summary>" +
                  percentile_table(rows[:3]) + "</details>")
    report.append("""<p>Début et fin en kHz équivalents, couverture en fraction et suivi sur 100.
Les moyennes et les écarts sont calculés sur les appariements communs à chaque paire.
Δ indique la configuration moins le témoin global. Pour les négatifs, la durée est la somme des
intervalles premier–dernier point des pistes retenues, avec chevauchements comptés par piste.</p>""")
    report.append('<h2 id="cartes">Sensibilité par horizon</h2>'
                  '<p>Lignes&nbsp;: SNR gauche. Colonnes&nbsp;: Evidence droite. '
                  'Chaque métrique utilise la même échelle de couleurs sur les huit horizons.</p>' +
                  heatmaps(rows))
    sensitivity = []
    for name, domain, column in (("Horizon", HORIZONS, 0), ("SNR gauche", LEFT, 1),
                                 ("Evidence droite", RIGHT, 2)):
        for value in domain:
            subset = [r for params, r in zip(GRID, rows[3:]) if params[column] == value]
            delta = [r["delta"][1] for r in subset if r["delta"][1] is not None]
            sensitivity.append((name, value, sum(r["admissible"] for r in subset),
                                min(r["losses"] for r in subset), max(r["losses"] for r in subset),
                                min(delta) if delta else None, max(delta) if delta else None))
    report.append(table(("Paramètre", "Valeur", "Admissibles", "Pertes min.", "Pertes max.",
                         "Δ fin min.", "Δ fin max."), sensitivity))
    report.append('<h2 id="grille">Grille complète</h2>')
    labels = ("Début", "Fin", "Couverture", "Suivi")
    for h in HORIZONS:
        subset = rows[3+(h-1)*36:3+h*36]
        report.append(f"<details><summary>Horizon {h} · 36 configurations</summary>" +
                      table(HEADERS, map(detail, subset)))
        for name in CONTROLS[1:]:
            report.append(f"<h3>Écarts face à {name}</h3>" + table(
                ("Configuration", "Communs", "Pertes", "Gains", "Δ début", "Δ fin",
                 "Δ couverture", "Δ suivi", "Δ pistes nég.", "Δ durée nég. (ms)"),
                ((r["label"], c["common"], c["losses"], c["gains"], *c["delta"],
                  r["negatives"]-rows[CONTROLS.index(name)]["negatives"],
                  r["negative_ms"]-rows[CONTROLS.index(name)]["negative_ms"])
                 for r in subset for c in [r["controls"][name]])))
        report.append("<h3>Percentiles et régressions individuelles face au global</h3>" +
                      percentile_table(subset) + "</details>")
    report.append('<h2 id="strates">Strates et incertitude</h2>'
                  '<p>Les sessions sont regroupées sans identité publiée. Les intervalles '
                  'percentiles à 95 % rééchantillonnent 2 000 fois les sessions entières '
                  'sur les appariements communs au témoin global. La sélection sur cette même '
                  'grille rend ces intervalles descriptifs.</p>')
    for label, group in groups.items():
        report.append(f"<h3>{label}</h3><p>{group['supported_sessions']} / {group['sessions']} "
                      f"sessions avec appariement commun. {group['sessions_with_losses']} "
                      "sessions avec perte.</p>")
        report.append(table(("Strate harmonique", "Appariés", "Communs", "Pertes", "Gains",
                             "Δ début", "Δ fin", "Δ couverture", "Δ suivi"),
                            ((k, r["matched"], r["common"], r["losses"], r["gains"], *r["delta"])
                             for k, r in group["harmonic"].items())))
        report.append(table(("Écart entre sessions", "Minimum", "Médiane", "Maximum"),
                            ((name, *values) for name, values in zip(labels, group["session_range"]))))
        report.append(table(("IC", "Borne basse", "Borne haute"),
                            ((f"Δ {name}", *pair)
                             for name, pair in zip(labels, group["bootstrap"]))))
    report.append(f"""<h2 id="protocole">Protocole et limites</h2>
<p>Base du laboratoire <code>{BASE_COMMIT}</code>. DSP <code>{DSP_COMMIT}</code>.
Protocole de rejeu <code>{protocol_hash}</code>.</p>
<p>Adaptive V4, ancrage automatique, Evidence réglée, raffinement sous-bin et garde anti-rebond
d’origine. La sonde expérimentale complète les bords avec un minimum SNR de 0 dB.
La complétion ordinaire des témoins utilise 17 dB. La grille désactive la garde historique de
faible confiance et conserve le minimum de points et de durée. Les adaptations de pente du suivi,
les règles harmoniques et les nouvelles règles anti-écho sont absentes du protocole.</p>
<p>Le seuil gauche utilise le SNR absolu. Le seuil droit utilise le pourcentage du maximum
d’Evidence sur la trajectoire dense protégée, figé avant la coupe. Les profils SNR et Evidence
proviennent de l’interpolation bilinéaire exacte aux points de la trajectoire. Le rejeu applique le
raffineur asymétrique sans FFT et conserve une tranche contiguë autour de l’ancre.</p>
<p>Sur un candidat positif et un candidat négatif, 216 comparaisons directes ont vérifié les
trajectoires et diagnostics du rejeu pour les 36 couples aux horizons 1, 4 et 8.</p>
<p>Le témoin global utilise un horizon illimité. W10 utilise quatre trames et la garde historique.
Anchor06 utilise une porte de 0,6 ms après l’ancre pour la recherche d’une lacune tardive.
Les trajectoires globales et W10 ont été vérifiées sur les 1 679 candidats retenus par le protocole.
Anchor06 a été reproduit et comparé à son témoin scellé sur les références positives, avec contrôle
du support sur les négatifs. Les scores A02 utilisent square_normals_v1 et 10 kHz/ms pour les bords.
Le lecteur A02 a relu les exports locaux.</p>
<p>L’admissibilité exige zéro perte, zéro erreur d’évaluation, des moyennes de couverture et de suivi
au moins égales au global (tolérance numérique 10⁻¹²) et au plus autant de pistes sur les négatifs.
Le classement trie par pertes, excès de pistes négatives, déficit de couverture/suivi et erreurs
moyennes de fin puis de début. Pareto utilise les deux erreurs de bord. La durée négative reste
descriptive. Les écarts individuels sont comptés au-delà de 10⁻¹² dans le sens défavorable.</p>
<p>Les garde-fous et l’appariement figé limitent l’interprétation aux trajectoires de ce détecteur.
Les faux positifs sont mesurés sur les négatifs confirmés. L’échantillon de développement et les
comparaisons multiples limitent la généralisation. Les autres partitions restent fermées.</p>""")
    report.append(table(("Sceau SHA-256", "Empreinte"), seals.items()))
    return "\n".join(report) + "\n"


def finish(args, records, exchange, protocol_hash, status):
    refs, values, negative = score(records, status)
    status("aggregate", 0, 3)
    rows, eligible, pareto, finalists = comparisons(values, negative)
    groups = strata(refs, values, finalists)
    aggregate = args.output / "grid-aggregate.json"
    save(aggregate, dict(rows=rows, eligible=[r["label"] for r in eligible],
                         pareto=[r["label"] for r in pareto], finalists=[r["label"] for r in finalists],
                         strata=groups, protocol=protocol_hash))
    status("aggregate", 1, 3)
    export_cases(args, records, exchange, finalists, refs, values)
    local_seal = args.output / "grid-seal.json"
    source = args.output / "grid-code.json"
    code_files = (ROOT / "tools/d04_window_grid.py", ROOT / "tools/d04_window_grid_report.py",
                  ROOT / "tests/test_d04_window_grid.py")
    save(source, dict(research={p.name: sha(p) for p in code_files}, a02_reader=sha(args.reader)))
    files = [aggregate, args.output / "protocol.json", source]
    for name in ("finalists", "worst-cases"):
        files.extend(sorted((args.output / name).glob("chirp_*")))
    save(local_seal, {p.relative_to(args.output).as_posix(): sha(p) for p in files})
    status("aggregate", 2, 3)
    seals = {"Développement": SEALS["frozen"], "W10": SEALS["window"],
             "Anchor06": SEALS["guard"], "Résultat local": sha(local_seal)}
    report = render(rows, eligible, pareto, finalists, groups, seals, protocol_hash)
    require(len(rows) == 291 and ".wav" not in report.lower() and
            all(ref["wav_path"] not in report and str(ref["wav_id"]) not in report for ref in refs),
            "Incomplete report or private identity found")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output / "grid-report.html"
    temporary.write_text(report, encoding="utf-8")
    args.report.write_text(temporary.read_text(encoding="utf-8"), encoding="utf-8")
    status("aggregate", 3, 3)
    status("complete", 1, 1)
