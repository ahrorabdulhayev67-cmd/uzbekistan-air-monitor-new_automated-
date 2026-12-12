"""Havo ifloslanishining meteorologik sharoitlari prognozi — turg'unlik indeksi toifalari va hududlar NMSH.

Har kuni (nmsh-daily workflow, NMSH dan keyin) keyingi 3 kun uchun:
  * turg'unlik indeksi: sutkadagi turg'un soatlar ulushi, %. Soat turg'un, agar shamol (10 m) < 2,0 m/s,
    aralashish qatlami < 500 m va shu hamda oldingi 3 soatdagi yog'in < 0,1 mm (T-3/T-4 tahlili, Toshkent 2021–2026);
  * toifa: I < 40 %, II 40–60 %, III 60–80 %, IV >= 80 % (T-5: Toshkentda REK oshish chastotasi 4 / 19 / 39 / 81 %);
  * hududlar NMSH: nmu_v1 modeli (nmu_model.json), hudud stansiyalari medianasi bo'yicha kechagi PM2.5;
    1-daraja: k >= 3 va P(>60) >= 0,3, yoki (kechagi PM2.5 > 60 va k >= 2) — Toshkent shahridan tashqari (H-2);
    Toshkent shahri — nmu_daily jadvalidagi bahodan olinadi;
  * 3 ta karta (CMA uslubi), MP4 animatsiya, rasmiy matn → storage maps/turg/; jadval → turg_daily.
Toshkent shahri: P parametri (RD 52.04.306-92) — kuzatilgan P (9 stansiya, silliq me'yor; p_meyor.json), guruh prognozi
  (1–2-kun R1, 3-kun R0), oqlanish 15-jadval chegaralari bilan → p_daily.
O'tgan kunlar tekshiriladi (oqlanish), ikki mezon bilan:
  * REK: III–IV toifa — sutkalik PM2.5 > 60 bo'lsa oqlangan; I–II — <= 60 bo'lsa oqlangan;
  * nisbiy: III–IV — PM2.5 hududning oldingi 30 kunlik medianasidan >= 1,2 marta yuqori bo'lsa oqlangan; I–II — aksincha;
  * NMSH: 1–2-daraja — PM2.5 > 60 bo'lsa oqlangan; boshqa holat — <= 60 bo'lsa oqlangan.
"""
import os, sys, io, json, time
from datetime import datetime, timedelta
from pathlib import Path
import numpy as np, pandas as pd

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
import nmsh_graphics as NG                    # fetch, _points, _smooth_field, flags, daily_feats, HOURLY
import nmu_daily as ND                        # MODEL, KP, REK, P1_THR, P2_THR, prob, TZ

TURG_U, TURG_H, TURG_YOGIN = 2.0, 500.0, 0.1
TOIFA = [(-1, 40, "#ffffff", "I — qulay"), (40, 60, "#cde9b5", "II — o'rtacha"),
         (60, 80, "#ffe55c", "III — noqulay"), (80, 101, "#f58a2a", "IV — juda noqulay")]
NISBIY_K, MED_KUN, MED_MIN = 1.2, 30, 10      # nisbiy mezon: 30 kunlik medianadan 1,2 marta; kamida 10 kun
CHIQ = {718, 737}                             # 718 — sensor siljishi gumoni, 737 — qamrov <= 11 %
HUDUD = {1703: "Andijon", 1706: "Buxoro", 1708: "Jizzax", 1710: "Qashqadaryo", 1712: "Navoiy", 1714: "Namangan",
         1718: "Samarqand", 1722: "Surxondaryo", 1724: "Sirdaryo", 1726: "Toshkent sh.", 1727: "Toshkent vil.",
         1730: "Farg'ona", 1733: "Xorazm", 1735: "Qoraqalpog'iston"}
SHAHAR = {1726: ("Toshkent", 41.31, 69.28), 1735: ("Nukus", 42.46, 59.60), 1733: ("Urganch", 41.55, 60.63),
          1706: ("Buxoro", 39.77, 64.42), 1712: ("Navoiy", 40.10, 65.38), 1718: ("Samarqand", 39.65, 66.96),
          1710: ("Qarshi", 38.86, 65.79), 1722: ("Termiz", 37.22, 67.28), 1708: ("Jizzax", 40.12, 67.84),
          1724: ("Guliston", 40.49, 68.78), 1714: ("Namangan", 41.00, 71.67), 1703: ("Andijon", 40.78, 72.34),
          1730: ("Farg'ona", 40.38, 71.79), 1727: ("Nurafshon", 41.04, 69.36)}
OFS = {"Namangan": (0, 9, "center"), "Andijon": (8, -3, "left"), "Farg'ona": (-2, -13, "center"), "Toshkent": (-7, 7, "right"),
       "Nurafshon": (8, -6, "left"), "Guliston": (-7, -2, "right"), "Jizzax": (-6, 5, "right"), "Navoiy": (-6, 5, "right"),
       "Termiz": (7, 1, "left"), "Qarshi": (6, -9, "left"), "Buxoro": (-6, -3, "right"), "Samarqand": (8, -6, "left")}
OY = NG.OY
BUDGET_S, BATCH, PAUSE = 600, 50, 6


def toifa(pct):
    return int(np.searchsorted([40, 60, 80], pct, side="right") + 1) if np.isfinite(pct) else None


def turg_kunlik(W):
    """W: soatlik (wind_speed_10m, boundary_layer_height, precipitation) → sutkalik turg'un soatlar ulushi, %."""
    quruq = W.precipitation.fillna(0).rolling(4, min_periods=1).sum() < TURG_YOGIN
    t = ((W.wind_speed_10m < TURG_U) & (W.boundary_layer_height < TURG_H) & quruq).astype(float)
    t[W.wind_speed_10m.isna() | W.boundary_layer_height.isna()] = np.nan
    g = t.resample("D")
    return (g.mean() * 100).where(g.count() >= 20)


# ---------------------------------------------------------------- kuzatuvlar
def obs(sb, a, b, step_days=2, stansiyalar=None):
    """obs_unified, [a, b) — sahifalab; timestamp — Toshkent vaqti "+00:00" bilan."""
    parts, t = [], a
    while t < b:
        t2 = min(t + timedelta(days=step_days), b); i = 0
        while True:
            q = (sb.table("obs_unified").select("timestamp,station_id,region_id,lat,lon,pm25")
                   .gte("timestamp", t.strftime("%Y-%m-%dT%H:%M:%S")).lt("timestamp", t2.strftime("%Y-%m-%dT%H:%M:%S")))
            if stansiyalar: q = q.in_("station_id", list(stansiyalar))
            r = q.order("timestamp").order("station_id").range(i, i + 999).execute().data
            parts += r
            if len(r) < 1000: break
            i += 1000
        t = t2
    o = pd.DataFrame(parts)
    if o.empty: return o
    o["t"] = pd.to_datetime(o.timestamp).dt.tz_localize(None).dt.floor("h")
    for c in ("pm25", "lat", "lon"): o[c] = pd.to_numeric(o[c], errors="coerce")
    o = o[~o.station_id.isin(CHIQ) & (o.pm25 >= 1) & o.region_id.isin(list(HUDUD))]
    return o


def hudud_soatlik(o):
    """Soatlik hudud qiymati — hudud stansiyalari medianasi (Toshkent shahrida >= 2 stansiya)."""
    g = o.groupby(["region_id", "t"]).pm25
    h = g.median().rename("pm25").reset_index().assign(n=g.count().values)
    return h[(h.region_id != 1726) | (h.n >= 2)]


def hudud_sutkalik(h, min_soat=18):
    h = h.assign(kun=h.t.dt.normalize())
    d = h.groupby(["region_id", "kun"]).pm25.agg(["mean", "count"]).reset_index()
    return d[d["count"] >= min_soat].rename(columns={"mean": "pm25", "count": "soat"})


# ---------------------------------------------------------------- hudud NMSH
def hudud_daraja(rid, k, p1, p2, d0):
    if p2 is not None and p2 >= ND.P2_THR: return "NMSH 2-daraja"
    if p1 is not None and k >= ND.KP["k"] and p1 >= ND.P1_THR: return "NMSH 1-daraja"
    if rid != 1726 and d0 is not None and d0 > ND.REK and k >= ND.KP["k"] - 1: return "NMSH 1-daraja"
    if k >= ND.KP["k"]: return "NMSH xavfi"
    return "Yo'q"


def hudud_nmsh(P, pm_prev, days, tash_rows):
    """P: region_id → (lat, lon). Har bir hudud nuqtasi uchun nmu_v1 xususiyatlari va daraja."""
    rids = list(P); lat = [P[r][0] for r in rids]; lon = [P[r][1] for r in rids]
    js = NG.fetch(lat, lon, past_days=31, forecast_days=4)
    out = {}
    for rid, j in zip(rids, js):
        d = NG.daily_feats(NG.hourly_frame(j)); d0 = pm_prev.get(rid)
        for lead, day in enumerate(days, 1):
            if day not in d.index or d.loc[day].isna().any(): continue
            r = d.loc[day]; k = int(sum(NG.flags(r, ND.KP))); p1 = p2 = None
            if d0 is not None:
                doy = day.day_of_year
                x = dict(shamol=r.shamol, log_aral=np.log(max(r.aral_qatlam, 10)), barq_tong=r.barq_tong, bosim_anom=r.bosim_anom,
                         log_pm_kecha=np.log(max(d0, 1)), oy_sin=np.sin(2 * np.pi * doy / 365.25), oy_cos=np.cos(2 * np.pi * doy / 365.25))
                p1, p2 = ND.prob(x, "rek1"), ND.prob(x, "rek2")
            lvl = hudud_daraja(rid, k, p1, p2, d0)
            if rid == 1726 and str(day.date()) in tash_rows:          # Toshkent shahri — rasmiy NMSH bahosi
                t = tash_rows[str(day.date())]; lvl, k, p1, p2 = t["daraja"], t["komplekslar"], t["p_rek1"], t["p_rek2"]
            out[(rid, day)] = dict(komplekslar=k, shamol=round(float(r.shamol), 2), aral_qatlam=round(float(r.aral_qatlam), 0),
                                   barq_tong=round(float(r.barq_tong), 2), bosim_anom=round(float(r.bosim_anom), 2),
                                   p_rek1=None if p1 is None else round(float(p1), 3),
                                   p_rek2=None if p2 is None else round(float(p2), 3), nmsh_daraja=lvl)
    return out


# ---------------------------------------------------------------- to'r
def grid_turg(uzb, days):
    G = NG._points(uzb, 0.5, 0.6); recs = []; t_end = time.monotonic() + BUDGET_S
    for i in range(0, len(G), BATCH):
        b = G.iloc[i:i + BATCH]
        for (_, p), j in zip(b.iterrows(), NG.fetch(b.lat.values, b.lon.values, past_days=0, forecast_days=4,
                                                     hourly="wind_speed_10m,boundary_layer_height,precipitation", deadline=t_end)):
            W = pd.DataFrame(j["hourly"]); W["time"] = pd.to_datetime(W["time"]); tp = turg_kunlik(W.set_index("time"))
            for day in days:
                if day in tp.index and np.isfinite(tp.loc[day]):
                    recs.append(dict(lat=p.lat, lon=p.lon, kun=day, turg_pct=float(tp.loc[day])))
        print(f"  Turg'unlik to'ri: {min(i + BATCH, len(G))}/{len(G)}", flush=True)
        time.sleep(PAUSE)
    return pd.DataFrame(recs)


# ---------------------------------------------------------------- grafika
class Karta:
    def __init__(self, adm):
        import matplotlib; matplotlib.use("Agg")
        import matplotlib.pyplot as plt, matplotlib.patheffects as pe, shapely
        import cartopy.crs as ccrs
        self.plt, self.pe, self.ccrs = plt, pe, ccrs
        plt.rcParams.update({"font.family": ["Liberation Sans", "Arial", "DejaVu Sans"]})
        self.adm = adm
        self.UZB = shapely.unary_union(adm.geometry.buffer(0.003)).buffer(-0.003)   # viloyatlar orasidagi bo'shliqlarsiz
        self.PROJ = ccrs.LambertConformal(central_longitude=64.5, central_latitude=41.0, standard_parallels=(38, 44))
        self.PC = ccrs.PlateCarree()
        b = self.PROJ.project_geometry(self.UZB, self.PC).bounds; mx, my = 0.03 * (b[2] - b[0]), 0.04 * (b[3] - b[1])
        self.EXT = [b[0] - mx, b[2] + mx, b[1] - my, b[3] + my]
        lon = np.arange(55.9, 73.3, 0.05); lat = np.arange(37.0, 45.7, 0.05); self.X, self.Y = np.meshgrid(lon, lat)
        self.ICH = shapely.contains_xy(self.UZB, self.X, self.Y)
        self.DARYO = self.KOL = []
        try:
            import cartopy.feature as cf
            self.DARYO = [g.intersection(self.UZB) for g in cf.RIVERS.with_scale("50m").geometries() if g.intersects(self.UZB)]
            self.KOL = [g.intersection(self.UZB) for g in cf.LAKES.with_scale("50m").geometries() if g.intersects(self.UZB)]
        except Exception as e:
            print("Natural Earth (daryo/ko'l) yuklanmadi:", repr(e), flush=True)

    def maydon(self, g):
        Z = NG._smooth_field(g.lon.values, g.lat.values, g.turg_pct.values, self.X, self.Y, sigma=1.5)
        return np.where(self.ICH, np.clip(Z, 0, 100), np.nan)

    def nuqtada(self, Z, lat, lon):
        i = int(np.argmin(np.abs(self.Y[:, 0] - lat))); j = int(np.argmin(np.abs(self.X[0] - lon)))
        return float(Z[i, j])

    def chiz(self, Z, d, nmsh):
        plt, pe, PC = self.plt, self.pe, self.PC
        from matplotlib.lines import Line2D
        from matplotlib.patches import Patch, Rectangle
        import shapely.affinity as saff
        INK = "#1c2633"
        fig = plt.figure(figsize=(11.5, 7.45))
        ax = fig.add_axes([0.035, 0.03, 0.945, 0.885], projection=self.PROJ); ax.set_anchor("N")
        ax.set_extent(self.EXT, crs=self.PROJ); ax.set_facecolor("white"); ax.spines["geo"].set_visible(False)
        ax.add_geometries([saff.translate(self.UZB, 0.07, -0.07)], crs=PC, facecolor="#00000018", edgecolor="none", zorder=1.1)
        ax.add_geometries([self.UZB], crs=PC, facecolor="white", edgecolor="none", zorder=1.2)
        ax.contourf(self.X, self.Y, Z, levels=[t[0] for t in TOIFA] + [101], colors=[t[2] for t in TOIFA], transform=PC, zorder=2)
        ax.contour(self.X, self.Y, Z, levels=[40, 60, 80], colors=["#9cc283", "#e0c020", "#d8701a"], linewidths=0.6, transform=PC, zorder=2.2)
        if self.KOL: ax.add_geometries(self.KOL, crs=PC, facecolor="#bcd6ea", edgecolor="#8fb6d6", lw=0.4, zorder=4)
        if self.DARYO: ax.add_geometries(self.DARYO, crs=PC, facecolor="none", edgecolor="#8fb6d6", lw=0.7, zorder=4)
        ax.add_geometries(self.adm.geometry, crs=PC, facecolor="none", edgecolor="#7d8790", lw=0.4, alpha=0.8, zorder=5)
        ax.add_geometries([self.UZB], crs=PC, facecolor="none", edgecolor="#26313d", lw=1.3, zorder=5.5)
        tr = PC._as_mpl_transform(ax)
        for rid, (nm, la, lo) in SHAHAR.items():
            lvl = nmsh.get(rid); tosh = nm == "Toshkent"
            if lvl == "NMSH 2-daraja": ax.plot(lo, la, "o", ms=12, mfc="#d62828", mec="white", mew=1.3, transform=PC, zorder=8)
            elif lvl == "NMSH 1-daraja": ax.plot(lo, la, "o", ms=12, mfc="white", mec="#d62828", mew=2.6, transform=PC, zorder=8)
            ax.plot(lo, la, "*" if tosh else "o", ms=10 if tosh else 3.8, color=INK, mec="white", mew=0.7 if tosh else 0.5, transform=PC, zorder=9)
            dx, dy, ha = OFS.get(nm, (6, 3, "left"))
            ax.annotate(nm, (lo, la), xycoords=tr, xytext=(dx, dy), textcoords="offset points", ha=ha, va="center",
                        fontsize=10.5 if tosh else 9.2, weight="bold" if tosh else "normal", color=INK,
                        path_effects=[pe.withStroke(linewidth=3, foreground="white")], zorder=10)
        x0, x1, y0, y1 = ax.get_extent(); bx, by = x0 + 0.76 * (x1 - x0), y0 + 0.06 * (y1 - y0); s = 200e3; h = 0.005 * (y1 - y0)
        for i in range(4):
            ax.add_patch(Rectangle((bx + i * s / 4, by), s / 4, h, fc="#26313d" if i % 2 == 0 else "white", ec="#26313d", lw=0.6, zorder=12))
        for v in (0, 100, 200):
            ax.text(bx + v * 1000, by + 2.6 * h, f"{v}", fontsize=7.5, color="#26313d", ha="center", zorder=12)
        ax.text(bx + s + 0.01 * (x1 - x0), by - 0.3 * h, "km", fontsize=7.5, color="#26313d", va="bottom", zorder=12)
        ax.annotate("", xy=(0.968, 0.955), xytext=(0.968, 0.89), xycoords="axes fraction",
                    arrowprops=dict(arrowstyle="-|>,head_width=0.35,head_length=0.7", color="#26313d", lw=1.3), zorder=12)
        ax.text(0.968, 0.87, "N", transform=ax.transAxes, ha="center", va="top", fontsize=9.5, weight="bold", color="#26313d", zorder=12)
        fig.text(0.5, 0.952, f"{d.day}-{OY[d.month - 1]} kuni havo ifloslanishining meteorologik sharoitlari prognozi",
                 ha="center", fontsize=16, weight="bold", color=INK)
        lg = [Patch(fc=c, ec="#a6abb0", lw=0.6, label=n) for _, _, c, n in TOIFA]
        lg += [Line2D([], [], ls="", marker="o", ms=11, mfc="white", mec="#d62828", mew=2.6, label="NMSH 1-daraja"),
               Line2D([], [], ls="", marker="o", ms=11, mfc="#d62828", mec="white", label="NMSH 2-daraja")]
        leg = ax.legend(handles=lg, loc="lower left", bbox_to_anchor=(0.0, 0.0), fontsize=9.6, title="Meteorologik sharoitlar",
                        title_fontsize=10, frameon=True, framealpha=1, facecolor="white", edgecolor="none", fancybox=False,
                        borderpad=0.9, handlelength=2.0, handleheight=1.1, labelspacing=0.6)
        leg._legend_box.align = "left"; leg.get_title().set_weight("bold"); leg.set_zorder(13)
        buf = io.BytesIO(); fig.savefig(buf, format="png", dpi=200, facecolor="white"); plt.close(fig)
        return buf.getvalue()


def animatsiya(pngs, fps=25, turish=3.0, otish=0.8, kenglik=1920):
    import imageio_ffmpeg, tempfile
    from PIL import Image
    K = []
    for b in pngs:
        im = Image.open(io.BytesIO(b)).convert("RGB"); w, h = im.size
        K.append(np.asarray(im.resize((kenglik, int(round(h * kenglik / w / 2) * 2)), Image.LANCZOS)))
    H = K[0].shape[0]; fn = Path(tempfile.mkdtemp()) / "a.mp4"
    yoz = imageio_ffmpeg.write_frames(str(fn), (kenglik, H), fps=fps, codec="libx264", pix_fmt_out="yuv420p", quality=None,
                                      macro_block_size=1, output_params=["-crf", "20", "-preset", "medium", "-movflags", "+faststart"])
    yoz.send(None); n_tur, n_ot = int(turish * fps), int(otish * fps)
    for i, k in enumerate(K):
        for _ in range(n_tur + (fps if i == len(K) - 1 else 0)): yoz.send(k)
        if i < len(K) - 1:
            a, b = k.astype(np.float32), K[i + 1].astype(np.float32)
            for j in range(1, n_ot + 1):
                t = j / (n_ot + 1); t = t * t * (3 - 2 * t); yoz.send((a * (1 - t) + b * t).astype(np.uint8))
    yoz.close()
    return fn.read_bytes()


# ---------------------------------------------------------------- rasmiy matn
VIL = {1703: "Andijon", 1706: "Buxoro", 1708: "Jizzax", 1710: "Qashqadaryo", 1712: "Navoiy", 1714: "Namangan",
       1718: "Samarqand", 1722: "Surxondaryo", 1724: "Sirdaryo", 1727: "Toshkent", 1730: "Farg'ona", 1733: "Xorazm"}
TARTIB = [1735, 1733, 1706, 1712, 1718, 1710, 1722, 1708, 1724, 1727, 1714, 1703, 1730, 1726]
VODIY = {1703, 1714, 1730}


def _qator(xs):
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " va " + xs[-1]


def joy(rids):
    """Hududlar ro'yxati — o'rin-joy kelishigida ("...viloyatlarida")."""
    rs = set(rids); items = []
    if VODIY <= rs: items.append("Farg'ona vodiysi"); rs -= VODIY
    if 1735 in rs: items.append("Qoraqalpog'iston Respublikasi")
    v = [VIL[r] for r in TARTIB if r in rs and r in VIL]
    if v: items.append(_qator(v) + (" viloyatlari" if len(v) > 1 else " viloyati"))
    s = (", ".join(items) + "da") if items else ""
    if 1726 in rs:
        s = (s + ", shuningdek, " if s else "") + "Toshkent shahri (va unga tutash hududlar)da"
    return s


def kunlar(ds):
    ds = sorted(ds)
    if len(ds) == 1: return f"{ds[0].day}-{OY[ds[0].month - 1]} kuni"
    ketma = all((b - a).days == 1 for a, b in zip(ds, ds[1:]))
    if all(d.month == ds[0].month for d in ds):
        oy = OY[ds[0].month - 1]
        return (f"{ds[0].day}-{ds[-1].day} {oy} kunlari" if ketma else f"{_qator([str(d.day) for d in ds])} {oy} kunlari")
    f = [f"{d.day}-{OY[d.month - 1]}" for d in ds]
    return (f"{f[0]} - {f[-1]} kunlari" if ketma else f"{_qator(f)} kunlari")


def guruhla(d):
    """d: {rid: set(kunlar)} → [(kunlar, [rid…])], kunlar bo'yicha guruhlangan."""
    g = {}
    for rid, ks in d.items():
        if ks: g.setdefault(tuple(sorted(ks)), []).append(rid)
    return sorted(g.items(), key=lambda x: (x[0][0], -len(x[1])))


def rasmiy_matn(T, N, days):
    """T: {(rid, kun): toifa}; N: {(rid, kun): NMSH daraja}. Paragraflar ro'yxati."""
    sar = f"{kunlar(days)} havo ifloslanishining meteorologik sharoitlari to'g'risida"
    mx = {r: max(T.get((r, d), 0) or 0 for d in days) for r in HUDUD}
    iv = {r: {d for d in days if T.get((r, d)) == 4} for r in HUDUD if mx[r] == 4}
    iii = {r: {d for d in days if (T.get((r, d)) or 0) >= 3} for r in HUDUD if mx[r] == 3}
    ii = [r for r in TARTIB if mx[r] == 2]; i_ = [r for r in TARTIB if mx[r] == 1]
    p = []
    if iv or iii:
        s = [f"{kunlar(k)} {joy(rs)} " + ("atmosfera havosida ifloslantiruvchi moddalarning tarqalishi uchun juda noqulay "
             "meteorologik sharoitlar kuzatilishi mumkin." if i == 0 else "ham juda noqulay meteorologik sharoitlar kuzatilishi mumkin.")
             for i, (k, rs) in enumerate(guruhla(iv))]
        s += [f"{kunlar(k)} {joy(rs)} " + ("noqulay meteorologik sharoitlar kutilmoqda." if i == 0 else "ham noqulay meteorologik sharoitlar kutilmoqda.")
             for i, (k, rs) in enumerate(guruhla(iii))]
        s.append("Shamolning sustligi va havoning vertikal aralashuvi susayishi natijasida ko'rsatilgan hududlarda atmosferaning "
                 "yer usti qatlamida ifloslantiruvchi moddalar konsentratsiyasining ortishi mumkin.")
        p.append(" ".join(s))
    q = []
    if ii: q.append(f"{joy(ii)} ifloslantiruvchi moddalarning tarqalishi uchun meteorologik sharoitlar o'rtacha bo'lishi kutilmoqda.")
    if i_: q.append(f"{joy(i_)} meteorologik sharoitlar asosan qulay bo'lishi kutilmoqda.")
    if not (iv or iii) and not ii: q = ["Respublika hududida ifloslantiruvchi moddalarning tarqalishi uchun meteorologik sharoitlar asosan qulay bo'lishi kutilmoqda."]
    if q: p.append(" ".join(x[0].upper() + x[1:] for x in q))
    for daraja in ("NMSH 2-daraja", "NMSH 1-daraja"):
        nd = {r: {d for d in days if N.get((r, d)) == daraja} for r in HUDUD}
        gr = guruhla(nd)
        if gr:
            qism = [f"{kunlar(k)} {joy(rs)}" for k, rs in gr]
            p.append(f"{_qator(qism)} noqulay meteorologik sharoitlar (NMSH) {daraja.split()[1]}si kutilmoqda.")
    for i, x in enumerate(p): p[i] = x[0].upper() + x[1:]
    return sar, p


# ---------------------------------------------------------------- P parametri (Toshkent shahri, RD 52.04.306-92)
PM = json.loads((HERE / "p_meyor.json").read_text(encoding="utf-8"))
P_ST = [int(s) for s in PM["stansiyalar"]]
MAVSUM = {12: "qish", 1: "qish", 2: "qish", 3: "bahor", 4: "bahor", 5: "bahor", 6: "yoz", 7: "yoz", 8: "yoz", 9: "kuz", 10: "kuz", 11: "kuz"}


def q_silliq(ts):
    """Shahar silliq me'yori (2021–2025, 3 garmonika), µg/m³."""
    t = 2 * np.pi * pd.DatetimeIndex(ts).dayofyear.values / PM["garmonik"]["davr_kun"]; k = PM["garmonik"]["koef"]
    return k[0] + sum(k[2 * j - 1] * np.cos(j * t) + k[2 * j] * np.sin(j * t) for j in (1, 2, 3))


def p_kunlik(o):
    """o: obs (soatlik, stansiyalar) → kunlik P: silliq me'yor (asosiy) va mavsumiy me'yor (rasmiy, solishtirish uchun)."""
    o = o[o.station_id.isin(P_ST)].drop_duplicates(["station_id", "t"])
    if o.empty: return pd.DataFrame(columns=["post", "n", "P", "P_rasmiy"])
    nis = o.station_id.astype(str).map(PM["nisbat"]).astype(float).values
    o = o.assign(kun=o.t.dt.normalize(), osh=o.pm25.values > 1.5 * q_silliq(o.t) * nis,
                 osh_r=o.pm25.values > 1.5 * o.t.dt.month.map(MAVSUM).map(PM["mavsumiy"]).astype(float).values * nis)
    return o.groupby("kun").agg(post=("station_id", "nunique"), n=("pm25", "size"), P=("osh", "mean"), P_rasmiy=("osh_r", "mean"))


def p_guruh(p):
    return None if p is None or not np.isfinite(p) else ("I" if p > PM["guruh_chegaralari"]["I"] else "II" if p > PM["guruh_chegaralari"]["III"] else "III")


def p_prognoz(lead, turg, p0):
    """R1 (1–2-kun): I — turg' >= 60 va P0 > 0,3; II — (turg' >= 60 va P0 > 0,2) yoki P0 > 0,35.
    R0 (3-kun): I — turg' >= 80; II — turg' >= 60. Tanlov: 2024-09…2026-10 qayta hisob, Bagrov H*, blokli bootstrap (P-10, P-11)."""
    if turg is None or not np.isfinite(turg): return None, None
    if PM["qoida"][str(lead)] == "R1":
        if p0 is None or not np.isfinite(p0): return None, None
        g = "I" if (turg >= 60 and p0 > 0.3) else "II" if ((turg >= 60 and p0 > 0.2) or p0 > 0.35) else "III"
        return g, "R1"
    return ("I" if turg >= 80 else "II" if turg >= 60 else "III"), "R0"


def p_oqlandi(g, p):
    t = PM["oqlanish_15_jadval"]
    return bool(p >= t["I_min"]) if g == "I" else bool(t["II"][0] <= p <= t["II"][1]) if g == "II" else bool(p <= t["III_max"])


def p_tekshir(sb, today, maks_kun=10):
    rows = (sb.table("p_daily").select("issue_date,target_date,guruh").is_("tekshirildi", "null")
              .lt("target_date", str(today.date())).order("target_date").limit(200).execute().data)
    if not rows: return
    R = pd.DataFrame(rows); tds = sorted(R.target_date.unique())[:maks_kun]
    o = obs(sb, datetime.fromisoformat(tds[0]), datetime.fromisoformat(tds[-1]) + timedelta(days=1), stansiyalar=P_ST)
    K = p_kunlik(o) if not o.empty else pd.DataFrame()
    hozir = datetime.now(ND.TZ).isoformat()
    for td in tds:
        kun = pd.Timestamp(td); u = dict(tekshirildi=hozir)
        if kun in K.index and K.loc[kun, "post"] >= 3 and K.loc[kun, "n"] >= 20:          # RD 52.04.306-92, 3.2
            k = K.loc[kun]
            u.update(obs_p=round(float(k.P), 3), obs_p_rasmiy=round(float(k.P_rasmiy), 3), obs_guruh=p_guruh(float(k.P)),
                     obs_post=int(k.post), obs_n=int(k.n))
        elif (today - kun).days < 3:
            continue
        for r in R[R.target_date == td].itertuples():
            v = dict(u)
            if "obs_p" in v and r.guruh: v["ok"] = p_oqlandi(r.guruh, v["obs_p"])
            sb.table("p_daily").update(v).eq("issue_date", r.issue_date).eq("target_date", td).execute()
        print(f"P tekshirildi {td}: {u.get('obs_p')}", flush=True)


# ---------------------------------------------------------------- oqlanish
def tekshir(sb, today, maks_kun=10):
    rows = (sb.table("turg_daily").select("issue_date,target_date,region_id,toifa,nmsh_daraja").is_("tekshirildi", "null")
              .lt("target_date", str(today.date())).order("target_date").limit(1000).execute().data)
    if not rows: return
    R = pd.DataFrame(rows); tds = sorted(R.target_date.unique())[:maks_kun]
    a = datetime.fromisoformat(tds[0]) - timedelta(days=MED_KUN + 1); b = datetime.fromisoformat(tds[-1]) + timedelta(days=1)
    o = obs(sb, a, b)
    if o.empty: print("Tekshiruv: kuzatuv yo'q"); return
    D = hudud_sutkalik(hudud_soatlik(o)).set_index(["region_id", "kun"])
    hozir = datetime.now(ND.TZ).isoformat()
    for td in tds:
        kun = pd.Timestamp(td)
        for rid in R[R.target_date == td].region_id.unique():
            rid = int(rid); upd = dict(tekshirildi=hozir)
            if (rid, kun) not in D.index and (today - kun).days < 3: continue      # kuzatuv kechikkan bo'lishi mumkin — keyingi safar
            if (rid, kun) in D.index:
                v = float(D.loc[(rid, kun), "pm25"]); oldin = D.loc[rid].pm25 if rid in D.index.get_level_values(0) else pd.Series(dtype=float)
                oldin = oldin[(oldin.index < kun) & (oldin.index >= kun - pd.Timedelta(days=MED_KUN))]
                med = float(oldin.median()) if len(oldin) >= MED_MIN else None
                upd.update(obs_pm25=round(v, 1), obs_soat=int(D.loc[(rid, kun), "soat"]), obs_rek1=bool(v > ND.REK),
                           obs_med30=None if med is None else round(med, 1),
                           obs_nisbiy=None if med is None else bool(v >= NISBIY_K * med))
            sel = R[(R.target_date == td) & (R.region_id == rid)]
            for r in sel.itertuples():
                u = dict(upd)
                if "obs_rek1" in u:
                    noq = (r.toifa or 0) >= 3
                    u["ok_toifa_rek"] = bool(noq == u["obs_rek1"])
                    u["ok_toifa_nisbiy"] = None if u["obs_nisbiy"] is None else bool(noq == u["obs_nisbiy"])
                    u["ok_nmsh"] = bool((r.nmsh_daraja in ("NMSH 1-daraja", "NMSH 2-daraja")) == u["obs_rek1"])
                (sb.table("turg_daily").update(u).eq("issue_date", r.issue_date).eq("target_date", td).eq("region_id", rid).execute())
        print(f"Tekshirildi {td}", flush=True)


# ---------------------------------------------------------------- asosiy
def main():
    import geopandas as gpd
    from supabase import create_client
    sb = create_client(os.environ["SUPABASE_URL"], os.environ["SUPABASE_KEY"])
    now = datetime.now(ND.TZ).replace(tzinfo=None); today = pd.Timestamp(now.date())
    days = [today + pd.Timedelta(days=k) for k in (1, 2, 3)]; stamp = f"{today:%Y-%m-%d}"
    xato = []

    # 1) kechagi PM2.5 va hudud nuqtalari (stansiyalar medianasi)
    o = obs(sb, now - timedelta(hours=26), now + timedelta(hours=1)); pm_prev, P = {}, {}
    Kb = p_kunlik(o[o.t >= today]) if not o.empty else pd.DataFrame()
    P0 = float(Kb.loc[today, "P"]) if today in Kb.index and Kb.loc[today, "post"] >= 3 and Kb.loc[today, "n"] >= 20 else None
    print(f"Toshkent P (bugun, {now:%H:%M} gacha): {P0}", flush=True)
    if not o.empty:
        o = o[o.t > now - timedelta(hours=24)]
        hs = hudud_soatlik(o).groupby("region_id").pm25.agg(["mean", "count"])
        pm_prev = {int(r): float(v["mean"]) for r, v in hs.iterrows() if v["count"] >= 12}
        st = o.groupby("station_id")[["region_id", "lat", "lon"]].median()
        P = {int(r): (float(g.lat.median()), float(g.lon.median())) for r, g in st.groupby("region_id")}
    for rid, (_, la, lo) in SHAHAR.items(): P.setdefault(rid, (la, lo))
    print("Kechagi PM2.5:", {HUDUD[r]: round(v) for r, v in pm_prev.items()}, flush=True)

    # 2) hudud NMSH
    tash = {r["target_date"]: r for r in sb.table("nmu_daily").select("target_date,daraja,komplekslar,p_rek1,p_rek2")
                                              .eq("issue_date", stamp).execute().data}
    N = hudud_nmsh(P, pm_prev, days, tash)

    # 3) turg'unlik to'ri, toifalar
    adm = gpd.read_file(HERE / "geo" / "uzb_adm1.geojson").to_crs(4326); uzb = adm.dissolve()
    time.sleep(30)                                                    # NMSH qadamidan keyin Open-Meteo daqiqalik limiti
    G = grid_turg(uzb, days)
    K = Karta(adm); Z = {d: K.maydon(G[G.kun == d]) for d in days if (G.kun == d).sum() > 20}
    rows = []
    for lead, d in enumerate(days, 1):
        if d not in Z: continue
        for rid in HUDUD:
            pct = K.nuqtada(Z[d], *P[rid])
            n = dict.fromkeys(["komplekslar", "shamol", "aral_qatlam", "barq_tong", "bosim_anom", "p_rek1", "p_rek2", "nmsh_daraja"])
            n.update(N.get((rid, d), {}))                                    # PostgREST: barcha qatorlarda kalitlar bir xil
            rows.append(dict(issue_date=stamp, target_date=str(d.date()), lead_days=lead, region_id=rid, hudud=HUDUD[rid],
                             turg_pct=round(pct, 1) if np.isfinite(pct) else None, toifa=toifa(pct), pm_prev=None if rid not in pm_prev
                             else round(pm_prev[rid], 1), ishonch="past" if lead == 3 else "odatiy", model=ND.MODEL["versiya"], **n))
    if rows:
        sb.table("turg_daily").upsert(rows, on_conflict="issue_date,target_date,region_id").execute()
    for r in rows:
        print(f"{r['target_date']} {r['hudud']:16s} turg' {r['turg_pct']}% → {r['toifa']}-toifa, {r.get('nmsh_daraja')}", flush=True)

    # 3b) Toshkent: P guruhi prognozi
    try:
        prow = []
        for r in rows:
            if r["region_id"] != 1726: continue
            g, q = p_prognoz(r["lead_days"], r["turg_pct"] if r["turg_pct"] is not None else np.nan, P0)
            if g: prow.append(dict(issue_date=stamp, target_date=r["target_date"], lead_days=r["lead_days"], turg_pct=r["turg_pct"],
                                   p0=None if P0 is None else round(P0, 3), guruh=g, qoida=q))
        if prow: sb.table("p_daily").upsert(prow, on_conflict="issue_date,target_date").execute()
        print("P prognozi:", [(x["target_date"], x["guruh"]) for x in prow], flush=True)
    except Exception as e:
        xato.append(f"P: {e!r}"); print("P xatosi:", repr(e), flush=True)

    # 4) kartalar, animatsiya, matn → storage
    stor = sb.storage.from_("maps")
    def put(nm, data, ctype):
        o_ = {"content-type": ctype, "cache-control": "300", "upsert": "true"}
        stor.upload(f"turg/latest/{nm}", data, o_); stor.upload(f"turg/arxiv/{stamp}_{nm}", data, o_)
    T = {(r["region_id"], pd.Timestamp(r["target_date"])): r["toifa"] for r in rows}
    ND_ = {(r["region_id"], pd.Timestamp(r["target_date"])): r.get("nmsh_daraja") for r in rows}
    kd = [d for d in days if d in Z]; pngs = []
    try:
        for i, d in enumerate(kd, 1):
            png = K.chiz(Z[d], d, {rid: ND_.get((rid, d)) for rid in HUDUD}); pngs.append(png); put(f"karta_{i}.png", png, "image/png")
        print("Kartalar yuklandi", flush=True)
    except Exception as e:
        xato.append(f"karta: {e!r}"); print("Karta xatosi:", repr(e), flush=True)
    if len(pngs) >= 2:
        try:
            put("animatsiya.mp4", animatsiya(pngs), "video/mp4"); print("Animatsiya yuklandi", flush=True)
        except Exception as e:
            xato.append(f"animatsiya: {e!r}"); print("Animatsiya xatosi:", repr(e), flush=True)
    sar, matn = rasmiy_matn(T, ND_, kd) if kd else ("", [])
    meta = dict(issue_date=stamp, yaratildi=f"{now:%Y-%m-%d %H:%M}", kunlar=[str(d.date()) for d in kd], kartalar=len(pngs),
                animatsiya=len(pngs) >= 2 and not any(x.startswith("animatsiya") for x in xato), sarlavha=sar, matn=matn,
                indeks=dict(shamol_lt=TURG_U, aral_qatlam_lt=TURG_H, yogin_lt=TURG_YOGIN), xato=xato)
    put("meta.json", json.dumps(meta, ensure_ascii=False).encode("utf-8"), "application/json")
    print(sar); print("\n".join(matn), flush=True)

    # 5) oqlanish
    try:
        tekshir(sb, today)
    except Exception as e:
        xato.append(f"tekshiruv: {e!r}"); print("Tekshiruv xatosi:", repr(e), flush=True)
    try:
        p_tekshir(sb, today)
    except Exception as e:
        xato.append(f"P tekshiruv: {e!r}"); print("P tekshiruv xatosi:", repr(e), flush=True)
    if xato:
        sys.exit("Xatolar: " + "; ".join(xato))


if __name__ == "__main__":
    main()
