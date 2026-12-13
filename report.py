#!/usr/bin/env python3
"""
Informe de líderes de fuerza relativa por correo.

Lee data/<pais>.json (generado por scanner.py), construye un archivo HTML independiente con la
lista de líderes de cada país (misma tabla que la web, separada por países, con las mismas
columnas y enlaces a TradingView) y lo envía como adjunto.

Uso:
  python report.py                  # genera data/informe.html y envía el correo si hay credenciales
  python report.py --no-send        # solo genera el archivo
Variables de entorno para el envío (en GitHub: Settings > Secrets and variables > Actions):
  SMTP_USER, SMTP_PASSWORD   obligatorias (en Gmail: contraseña de aplicación)
  EMAIL_TO                   destinatario (por defecto, el propio SMTP_USER)
  SMTP_HOST (smtp.gmail.com), SMTP_PORT (465)
"""
import argparse
import datetime as dt
import html
import json
import os
import smtplib
import ssl
import sys
import urllib.parse
from email.message import EmailMessage

DATA = "data"
CFG_FILE = "report_config.json"
# Solo EEUU y Japón conservan los mínimos de la web; en el resto de países los filtros valen 0.
KEEP_FILTERS = {"us", "jp"}
COUNTRY_NAMES = {"us": "Estados Unidos", "de": "Alemania", "it": "Italia", "es": "España", "jp": "Japón",
                 "fr": "Francia", "uk": "Reino Unido", "ca": "Canadá"}

CSS = """
:root{--bg:#0b1018;--surface:#111a28;--surface-2:#16223a;--line:#223049;--line-soft:#1a2639;--text:#e3eaf5;--muted:#8394ad;
--accent:#5aa9ff;--pos:#3ddc97;--warn:#f5b94a;--neg:#ff7a8a;color-scheme:dark}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.5 "Segoe UI",system-ui,-apple-system,Roboto,Arial,sans-serif;font-variant-numeric:tabular-nums}
.wrap{max-width:1560px;margin:0 auto;padding:26px 20px 50px}
h1{font-size:30px;margin:0 0 6px;letter-spacing:-.02em}h2{font-size:20px;margin:0}
.muted{color:var(--muted)}a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}
.nav{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 24px}
.nav a{border:1px solid var(--line);border-radius:999px;padding:4px 14px;background:var(--surface)}
.card{background:var(--surface);border:1px solid var(--line);border-radius:10px;margin:0 0 30px;overflow:hidden}
.card>header{padding:16px 18px;border-bottom:1px solid var(--line);background:var(--surface-2);display:flex;flex-wrap:wrap;gap:6px 18px;align-items:baseline;justify-content:space-between}
.card .count{font-size:13px;color:var(--muted)}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 6px;text-align:left;border-bottom:1px solid var(--line-soft);vertical-align:middle}
th{background:var(--surface-2);color:#b7c4d8;font-weight:600;font-size:12px;line-height:1.2;vertical-align:bottom}
th.r,td.r{text-align:right}
tbody tr:hover td{background:#142033}
td.name,td.sec{max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tk{font-weight:600}.ex{color:var(--muted);font-size:11.5px;margin-left:5px}
.pos{color:var(--pos)}.neg{color:var(--neg)}.warn{color:var(--warn)}
.rt{display:inline-block;min-width:32px;text-align:center;padding:1px 7px;border-radius:6px;font-weight:700}
.lead,.macd{display:inline-block;padding:1px 7px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.lead{background:rgba(159,216,255,.16);border:1px solid rgba(159,216,255,.55);color:#9fd8ff}
.macd{background:rgba(245,185,74,.14);border:1px solid rgba(245,185,74,.55);color:#f5b94a}
.macd.neg{background:rgba(131,148,173,.12);border-color:rgba(131,148,173,.5);color:#b7c4d8}
.empty{padding:22px;color:var(--muted)}
.legend{font-size:12.5px;color:var(--muted);margin:0 0 22px;display:flex;flex-wrap:wrap;gap:6px 20px;align-items:center}
.ld{display:inline-block;width:11px;height:11px;border-radius:50%;margin-right:6px;vertical-align:-1px}
.foot{font-size:12.5px;color:var(--muted);margin-top:24px;max-width:110ch}
svg{display:block}
"""

COLS = [
    ("Ticker", ""), ("Empresa", ""), ("Sector", ""), ("Industria", ""), ("ADR%", "r"), ("Sesiones atrás", "r"),
    ("RS vs máx. 250s", "r"), ("Sobre máx. previo", "r"), ("Rating hoy", "r"), ("Rating · 20 s", ""),
    ("Perf. última semana", "r"), ("RS antes que precio", "r"), ("MACD 4h", "r"),
]
TIPS = {
    "Rating · 20 s": "Rating de la acción en las últimas 20 sesiones. Punto azul claro: nuevo máximo de RS. Punto azul oscuro: nuevo máximo de precio. Punto doble: ambos.",
    "Perf. última semana": "Cambio porcentual del precio en las últimas 5 sesiones.",
    "RS antes que precio": "Nuevo máximo de RS sin que el precio haya hecho nuevo máximo todavía.",
    "MACD 4h": "Histograma del MACD en 4 horas por debajo de 0. Ámbar: además hubo un nuevo máximo de RS antes del cruce. Gris: sin ese máximo previo.",
}


def esc(s):
    return html.escape("" if s is None else str(s), quote=True)


def es(v, nd=2):
    """Número con formato español: 1.234,56"""
    if v is None:
        return "—"
    t = f"{v:,.{nd}f}"
    return t.replace(",", "§").replace(".", ",").replace("§", ".")


def sgn(v, nd=2):
    return ("+" if v > 0 else "") + es(v, nd) + "%"


def fmt_date(s):
    try:
        return dt.datetime.strptime(s, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:  # noqa: BLE001
        return s or ""


def rating_bg(v):
    if v >= 90:
        return "rgba(61,220,151,.38)"
    if v >= 70:
        return "rgba(61,220,151,.20)"
    if v >= 40:
        return "transparent"
    if v >= 20:
        return "rgba(255,122,138,.16)"
    return "rgba(255,122,138,.32)"


def rating_chart(ratings, hr, hp, dates):
    """Gráfico de rating de 20 sesiones con puntos de máximos (igual que en la web)."""
    if not ratings or len(ratings) < 2:
        return '<span class="muted">—</span>'
    w, h, pad = 132, 34, 7
    n = len(ratings)
    mn, mx = min(ratings), max(ratings)
    if mx - mn < 8:
        c = (mx + mn) / 2
        mn, mx = c - 4, c + 4
    X = lambda i: pad + i / (n - 1) * (w - 2 * pad)          # noqa: E731
    Y = lambda v: h - pad - (v - mn) / (mx - mn) * (h - 2 * pad)   # noqa: E731
    pts = " ".join(f"{X(i):.1f},{Y(v):.1f}" for i, v in enumerate(ratings))
    on = lambda seq, i: bool(seq) and str(seq[i]) in ("1", "True")   # noqa: E731
    dots = []
    for i, v in enumerate(ratings):
        r_hi, p_hi = on(hr, i), on(hp, i)
        if not (r_hi or p_hi):
            continue
        tip = " y ".join(t for t, c in (("nuevo máximo de RS", r_hi), ("nuevo máximo de precio", p_hi)) if c)
        d = fmt_date(dates[i])[:5] if dates and i < len(dates) else ""
        g = ""
        if p_hi:
            g += f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="4.6" fill="#2563d8" stroke="#cfe3ff" stroke-width="1"/>'
        if r_hi:
            g += f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="{2.1 if p_hi else 3.6}" fill="#9fd8ff"/>'
        dots.append(f"<g>{g}<title>{esc(d)}: {tip}</title></g>")
    label = " · ".join(f"{fmt_date(dates[i])[:5] if dates and i < len(dates) else i + 1}: {v}" for i, v in enumerate(ratings))
    return (f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img"><title>{esc(label)}</title>'
            f'<polyline fill="none" stroke="#8a9bb5" stroke-width="1.6" stroke-linejoin="round" points="{pts}"/>{"".join(dots)}</svg>')


def lead_cell(ld, dp):
    if ld is None:
        return '<span class="muted">—</span>'
    when = "hoy" if ld == 0 else f"hace {ld} ses."
    extra = f" (el precio está un {es(abs(dp), 2)}% por debajo de su máximo de 250 sesiones)" if dp is not None else ""
    return f'<span class="lead" title="{esc("Nuevo máximo de RS " + when + " sin nuevo máximo de precio" + extra)}">RS ▲ {when}</span>'


def macd_cell(mn, md, mr):
    if mr is not None:
        when = "hoy" if md == 0 else f"hace {md} ses."
        return f'<span class="macd" title="{esc(f"Histograma MACD 4h < 0 {when}; antes hubo un nuevo máximo de RS hace {mr} ses.")}">MACD 4h ▼ {when}</span>'
    if mn and mn > 0:
        suffix = "" if md is None else (" · hoy" if md == 0 else f" · {md} ses.")
        return f'<span class="macd neg" title="Histograma MACD 4h por debajo de 0, sin máximo de RS previo.">MACD 4h &lt; 0{suffix}</span>'
    return '<span class="muted">—</span>'


def passes_filters(r, d, code):
    """Mismos filtros por defecto que la web: US y JP conservan los mínimos; el resto, sin filtros."""
    if code not in KEEP_FILTERS:
        return True
    return ((r.get("price") or 0) >= d["price"] and (r.get("value_usd") or 0) >= d["value_usd"]
            and (r.get("vol10") or 0) >= d["vol10"] and (r.get("adr") or 0) >= d["adr"])


def tv_url(t):
    return "https://www.tradingview.com/chart/?symbol=" + urllib.parse.quote(t, safe="")


def country_section(code, d):
    meta, rows = d["meta"], d.get("rows", [])
    keep = [r for r in rows if passes_filters(r, meta["defaults"], code)]
    keep.sort(key=lambda r: (r.get("ago") if r.get("ago") is not None else 99, -(r.get("above") or 0)))
    dates = d.get("industry_dates") or []
    name = COUNTRY_NAMES.get(code, meta.get("name", code.upper()))
    head = "".join(f'<th class="{c}" title="{esc(TIPS.get(t, ""))}">{esc(t)}</th>' for t, c in COLS)
    body = []
    for r in keep:
        sym = r.get("sym") or r["t"].split(":")[-1]
        ago = '<span class="pos">hoy</span>' if r.get("ago") == 0 else esc(r.get("ago"))
        ratio = r.get("rs_ratio")
        rcls = "pos" if ratio is not None and ratio >= 0.995 else ("warn" if ratio is not None and ratio < 0.95 else "")
        ratio_html = "—" if ratio is None else f'<span class="{rcls}">{es(ratio * 100)}%</span>'
        above = "—" if r.get("above") is None else "+" + es(r["above"]) + "%"
        rt = r.get("rt")
        rt_html = "—" if rt is None else f'<span class="rt" style="background:{rating_bg(rt)}">{rt}</span>'
        pw = r.get("pw")
        pw_html = '<span class="muted">—</span>' if pw is None else f'<span class="{"pos" if pw > 0 else "neg" if pw < 0 else ""}">{sgn(pw)}</span>'
        ex = "" if code == "us" else f'<span class="ex">{esc(r.get("ex", ""))}</span>'
        body.append(
            "<tr>"
            f'<td><a class="tk" href="{esc(tv_url(r["t"]))}" target="_blank" rel="noopener" title="Abrir el gráfico en TradingView">{esc(sym)}</a>{ex}</td>'
            f'<td class="name" title="{esc(r.get("name"))}">{esc(r.get("name"))}</td>'
            f'<td class="sec" title="{esc(r.get("sector"))}">{esc(r.get("sector"))}</td>'
            f'<td class="sec" title="{esc(r.get("industry"))}">{esc(r.get("industry") or "—")}</td>'
            f'<td class="r">{es(r.get("adr"), 2)}%</td><td class="r">{ago}</td><td class="r">{ratio_html}</td>'
            f'<td class="r">{above}</td><td class="r">{rt_html}</td>'
            f'<td>{rating_chart(r.get("rts"), r.get("hr"), r.get("hp"), dates)}</td>'
            f'<td class="r">{pw_html}</td><td class="r">{lead_cell(r.get("lead"), r.get("dp"))}</td>'
            f'<td class="r">{macd_cell(r.get("mn"), r.get("md"), r.get("mr"))}</td>'
            "</tr>")
    table = (f'<div style="overflow-x:auto"><table><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'
             if body else '<div class="empty">Ninguna acción cumple los filtros en este país.</div>')
    flt = ("filtros por defecto de la web (precio, volumen medio, acciones medias y ADR mínimo)" if code in KEEP_FILTERS
           else "sin filtros (mínimos a 0)")
    sec = (f'<section class="card" id="{esc(code)}"><header><h2>{esc(name)} <span class="muted" style="font-size:14px;font-weight:400">'
           f'· {esc(meta.get("benchmark_name", ""))}</span></h2>'
           f'<span class="count">{len(keep)} acciones · datos a {fmt_date(meta.get("last_date"))} · {flt}</span></header>{table}</section>')
    return sec, len(keep), meta


def build(countries, data_dir=DATA, base_url=""):
    sections, summary = [], []
    for code in countries:
        path = os.path.join(data_dir, f"{code}.json")
        if not os.path.exists(path):
            summary.append((code, None, None))
            continue
        d = json.load(open(path, encoding="utf-8"))
        sec, n, meta = country_section(code, d)
        sections.append(sec)
        summary.append((code, n, meta.get("last_date")))
    now = dt.datetime.now(dt.timezone.utc).strftime("%d/%m/%Y %H:%M UTC")
    nav = "".join(f'<a href="#{esc(c)}">{esc(COUNTRY_NAMES.get(c, c.upper()))}' + (f' · {n}' if n is not None else " · sin datos") + "</a>"
                  for c, n, _ in summary)
    web = f'<p class="muted">Web completa: <a href="{esc(base_url)}">{esc(base_url)}</a></p>' if base_url else ""
    legend = ('<div class="legend"><span><span class="ld" style="background:#9fd8ff"></span>Nuevo máximo de RS (250 sesiones)</span>'
              '<span><span class="ld" style="background:#2563d8;border:1px solid #cfe3ff"></span>Nuevo máximo de precio</span>'
              '<span><span class="macd">MACD 4h ▼</span> histograma 4 h &lt; 0 tras un máximo de RS</span>'
              '<span><span class="macd neg">MACD 4h &lt; 0</span> sin máximo de RS previo</span>'
              '<span><span class="lead">RS ▲</span> RS en máximos antes que el precio</span>')
    page = (f'<!DOCTYPE html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>RS Leaders · líderes de fuerza relativa</title><style>{CSS}</style></head><body><div class=\"wrap\">"
            f'<h1>RS Leaders · líderes de fuerza relativa</h1>'
            f'<p class="muted">Acciones con nuevo máximo de fuerza relativa a 250 sesiones frente a su índice de referencia en las últimas 10 sesiones. '
            f"Informe generado el {now}. Pulsa un ticker para abrir su gráfico en TradingView.</p>{web}"
            f'<nav class="nav">{nav}</nav>{legend}{"".join(sections)}'
            f'<p class="foot">Solo para investigación. La fuerza relativa es un cociente de precios, no una recomendación. '
            f"Los datos pueden llegar con retraso o incompletos; confirma el gráfico y la liquidez antes de actuar.</p></div></body></html>")
    return page, summary


def send_mail(page, summary, subject, to, user, password, host="smtp.gmail.com", port=465, filename="rs-leaders.html"):
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    lines = ["Adjunto el informe de líderes de fuerza relativa (ábrelo en el navegador; el ticker abre TradingView).", ""]
    for code, n, last in summary:
        label = COUNTRY_NAMES.get(code, code.upper())
        lines.append(f"- {label}: " + ("sin datos" if n is None else f"{n} acciones (datos a {fmt_date(last)})"))
    msg.set_content("\n".join(lines))
    msg.add_attachment(page.encode("utf-8"), maintype="text", subtype="html", filename=filename)
    if int(port) == 465:
        with smtplib.SMTP_SSL(host, int(port), context=ssl.create_default_context()) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, int(port)) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(user, password)
            s.send_message(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--data", default=DATA)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    cfg = {"countries": ["us", "de", "it", "es"]}
    if os.path.exists(CFG_FILE):
        try:
            cfg.update(json.load(open(CFG_FILE, encoding="utf-8")))
        except Exception as e:  # noqa: BLE001
            print(f"report_config.json no válido ({e}); se usan los valores por defecto")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    base = f"https://{repo.split('/')[0]}.github.io/{repo.split('/')[1]}/" if "/" in repo else ""
    page, summary = build(cfg["countries"], args.data, base)

    out = args.out or os.path.join(args.data, "informe.html")
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    print(f"Informe guardado en {out}")
    for code, n, last in summary:
        print(f"  {code}: {'sin datos' if n is None else f'{n} acciones (datos a {last})'}")
    if args.no_send:
        return

    user, pw = os.environ.get("SMTP_USER", ""), os.environ.get("SMTP_PASSWORD", "")
    if not user or not pw:
        print("Correo no configurado (faltan los secretos SMTP_USER y SMTP_PASSWORD): no se envía.")
        return
    to = os.environ.get("EMAIL_TO") or user
    lasts = [l for _, n, l in summary if l]
    stamp = max(lasts) if lasts else dt.date.today().isoformat()
    subject = f"RS Leaders · líderes de fuerza relativa · {', '.join(c.upper() for c in cfg['countries'])} · {fmt_date(stamp)}"
    try:
        send_mail(page, summary, subject, to, user, pw, os.environ.get("SMTP_HOST") or "smtp.gmail.com",
                  os.environ.get("SMTP_PORT") or 465, f"rs-leaders-{stamp}.html")
    except Exception as e:  # noqa: BLE001
        print(f"No se pudo enviar el correo: {e}")
        sys.exit(1)
    print(f"Correo enviado a {to}")


if __name__ == "__main__":
    main()
