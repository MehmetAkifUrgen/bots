"""Three.js 3D Live Trading Dashboard + Gemini AI Position Target Analyzer."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from typing import Any

import requests

DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="tr">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>v3.15 4S Erken Kıpırtı — 3D AI Terminal</title>
  <script src="https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"></script>
  <style>
    :root {
      --bg: #05070e;
      --panel: rgba(12, 18, 34, 0.72);
      --border: rgba(88, 166, 255, 0.22);
      --accent: #00f5d4;
      --accent2: #7b61ff;
      --green: #00e676;
      --red: #ff3d71;
      --orange: #ffaa00;
      --text: #e6edf3;
      --muted: #8b949e;
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      background: var(--bg);
      color: var(--text);
      font-family: 'Inter', -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      overflow-x: hidden;
      min-height: 100vh;
    }
    #bg-canvas {
      position: fixed;
      top: 0; left: 0;
      width: 100vw; height: 100vh;
      z-index: 0;
      pointer-events: auto;
    }
    .hud {
      position: relative;
      z-index: 2;
      max-width: 1320px;
      margin: 0 auto;
      padding: 20px;
      pointer-events: none;
    }
    .hud * { pointer-events: auto; }
    .topbar {
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 14px;
      background: var(--panel);
      backdrop-filter: blur(16px);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 16px 22px;
      margin-bottom: 18px;
      box-shadow: 0 8px 32px rgba(0, 0, 0, 0.45);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .pulse-dot {
      width: 12px; height: 12px;
      border-radius: 50%;
      background: var(--green);
      box-shadow: 0 0 12px var(--green);
      animation: pulse 1.6s infinite;
    }
    @keyframes pulse {
      0%, 100% { transform: scale(1); opacity: 1; }
      50% { transform: scale(1.45); opacity: 0.55; }
    }
    .brand h1 {
      font-size: 1.15rem;
      font-weight: 700;
      letter-spacing: 0.4px;
      background: linear-gradient(90deg, var(--accent), #58a6ff, var(--accent2));
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
    }
    .brand small { color: var(--muted); font-size: 0.78rem; display: block; margin-top: 2px; }
    .stats-row {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      margin-bottom: 18px;
    }
    .stat-card {
      background: var(--panel);
      backdrop-filter: blur(14px);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 14px 16px;
      transition: transform 0.2s ease, border-color 0.2s ease;
    }
    .stat-card:hover { transform: translateY(-2px); border-color: var(--accent); }
    .stat-label { font-size: 0.74rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.6px; }
    .stat-val { font-size: 1.35rem; font-weight: 700; margin-top: 6px; }
    .grid-main {
      display: grid;
      grid-template-columns: 1.5fr 1fr;
      gap: 18px;
    }
    @media (max-width: 960px) { .grid-main { grid-template-columns: 1fr; } }
    .section-card {
      background: var(--panel);
      backdrop-filter: blur(16px);
      border: 1px solid var(--border);
      border-radius: 16px;
      padding: 18px;
      box-shadow: 0 8px 32px rgba(0, 0, 0, 0.4);
    }
    .section-title {
      font-size: 0.95rem;
      font-weight: 600;
      margin-bottom: 14px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      color: var(--accent);
    }
    .pos-list { display: flex; flex-direction: column; gap: 12px; }
    .pos-card {
      background: rgba(20, 28, 50, 0.75);
      border: 1px solid rgba(255,255,255,0.08);
      border-radius: 12px;
      padding: 14px;
      transition: border-color 0.2s;
    }
    .pos-card:hover { border-color: rgba(0, 245, 212, 0.45); }
    .pos-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 10px;
    }
    .pos-sym { font-size: 1.08rem; font-weight: 700; }
    .badge {
      font-size: 0.72rem;
      padding: 3px 8px;
      border-radius: 999px;
      font-weight: 600;
      background: rgba(0, 245, 212, 0.14);
      color: var(--accent);
      border: 1px solid rgba(0, 245, 212, 0.3);
    }
    .badge.real { background: rgba(255, 170, 0, 0.14); color: var(--orange); border-color: rgba(255, 170, 0, 0.35); }
    .pos-meta {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      font-size: 0.8rem;
      color: var(--muted);
      margin-bottom: 10px;
    }
    .pos-meta b { color: var(--text); display: block; font-size: 0.88rem; margin-top: 2px; }
    .pnl-pos { color: var(--green) !important; }
    .pnl-neg { color: var(--red) !important; }
    .ai-btn {
      width: 100%;
      padding: 9px 14px;
      border: none;
      border-radius: 9px;
      background: linear-gradient(90deg, var(--accent2), #00c6ff);
      color: #fff;
      font-weight: 600;
      font-size: 0.84rem;
      cursor: pointer;
      transition: opacity 0.2s, transform 0.15s;
    }
    .ai-btn:hover { opacity: 0.92; transform: translateY(-1px); }
    .ai-btn:disabled { opacity: 0.5; cursor: wait; }
    .ai-box {
      margin-top: 10px;
      padding: 12px;
      border-radius: 10px;
      background: rgba(5, 10, 22, 0.85);
      border: 1px solid rgba(123, 97, 255, 0.35);
      font-size: 0.84rem;
      line-height: 1.5;
      white-space: pre-wrap;
      display: none;
    }
    .key-bar {
      display: flex;
      gap: 8px;
      margin-bottom: 12px;
    }
    .key-bar input {
      flex: 1;
      background: rgba(8, 12, 24, 0.85);
      border: 1px solid var(--border);
      color: var(--text);
      padding: 8px 12px;
      border-radius: 8px;
      font-size: 0.82rem;
    }
    .closed-item {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 9px 0;
      border-bottom: 1px solid rgba(255,255,255,0.06);
      font-size: 0.82rem;
    }
    .closed-item:last-child { border-bottom: none; }
    .empty { color: var(--muted); font-size: 0.86rem; text-align: center; padding: 24px 0; }
  </style>
</head>
<body>
  <canvas id="bg-canvas"></canvas>

  <div class="hud">
    <div class="topbar">
      <div class="brand">
        <div class="pulse-dot" id="status-dot"></div>
        <div>
          <h1>v3.15 4S ERKEN KIPIRTI — 3D AI TERMINAL</h1>
          <small id="scan-info">Bağlanıyor...</small>
        </div>
      </div>
      <div style="font-size:0.82rem; color:var(--muted);">
        4S (4H) | WR &ge; %80 | Getiri &ge; %450 | Stop -%3.20 | TP1 +%2.40 Trailing
      </div>
    </div>

    <div class="stats-row">
      <div class="stat-card">
        <div class="stat-label">Sanal Kasa</div>
        <div class="stat-val" id="paper-bal">$--</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Açık Pozisyon</div>
        <div class="stat-val" id="open-count">0 / 5</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Taranan Coin</div>
        <div class="stat-val" id="scanned-count">0</div>
      </div>
      <div class="stat-card">
        <div class="stat-label">Sinyal (WR&ge;80)</div>
        <div class="stat-val" id="qual-count">0</div>
      </div>
    </div>

    <div class="grid-main">
      <div class="section-card">
        <div class="section-title">
          <span>🚀 Aktif Pozisyonlar & Gemini AI Hedef Analizi</span>
          <span style="font-size:0.75rem; color:var(--muted);">3D Küreler Canlı PnL'e Göre Parlar</span>
        </div>
        <div class="key-bar">
          <input type="password" id="gemini-key" placeholder="Opsiyonel: Gemini API Key (Railway'de tanımlıysa boş bırak)" />
        </div>
        <div class="pos-list" id="pos-list">
          <div class="empty">Aktif pozisyon aranıyor...</div>
        </div>
      </div>

      <div class="section-card">
        <div class="section-title">
          <span>🧾 Son Kapanan İşlemler</span>
        </div>
        <div id="closed-list">
          <div class="empty">Henüz kapanan işlem yok.</div>
        </div>
      </div>
    </div>
  </div>

  <script>
    // === THREE.JS 3D CYBER SCENE ===
    const canvas = document.getElementById('bg-canvas');
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    renderer.setSize(window.innerWidth, window.innerHeight);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

    const scene = new THREE.Scene();
    scene.fog = new THREE.FogExp2(0x05070e, 0.025);

    const camera = new THREE.PerspectiveCamera(60, window.innerWidth / window.innerHeight, 0.1, 200);
    camera.position.set(0, 8, 24);

    // Particle starfield
    const starGeo = new THREE.BufferGeometry();
    const starCount = 1200;
    const starPos = new Float32Array(starCount * 3);
    for (let i = 0; i < starCount * 3; i++) {
      starPos[i] = (Math.random() - 0.5) * 90;
    }
    starGeo.setAttribute('position', new THREE.BufferAttribute(starPos, 3));
    const starMat = new THREE.PointsMaterial({ color: 0x58a6ff, size: 0.16, transparent: true, opacity: 0.7 });
    const stars = new THREE.Points(starGeo, starMat);
    scene.add(stars);

    // Animated cyber wave grid
    const gridGeo = new THREE.PlaneGeometry(70, 70, 42, 42);
    gridGeo.rotateX(-Math.PI / 2);
    const gridMat = new THREE.MeshBasicMaterial({ color: 0x00f5d4, wireframe: true, transparent: true, opacity: 0.14 });
    const gridMesh = new THREE.Mesh(gridGeo, gridMat);
    gridMesh.position.y = -6;
    scene.add(gridMesh);

    // Position 3D orbs group
    const orbsGroup = new THREE.Group();
    scene.add(orbsGroup);
    let orbMeshes = [];

    function syncOrbs(positions) {
      while (orbsGroup.children.length > 0) {
        orbsGroup.remove(orbsGroup.children[0]);
      }
      orbMeshes = [];
      const count = Math.max(positions.length, 1);
      positions.forEach((p, idx) => {
        const pnl = Number(p.pnl_pct || 0);
        const color = pnl >= 0 ? 0x00e676 : 0xff3d71;
        const geo = new THREE.IcosahedronGeometry(1.4, 2);
        const mat = new THREE.MeshBasicMaterial({ color, wireframe: true, transparent: true, opacity: 0.85 });
        const orb = new THREE.Mesh(geo, mat);
        const angle = (idx / count) * Math.PI * 2;
        const radius = positions.length === 1 ? 0 : 7.5;
        orb.position.set(Math.cos(angle) * radius, 1.5, Math.sin(angle) * radius);

        const ringGeo = new THREE.TorusGeometry(2.1, 0.05, 8, 48);
        const ringMat = new THREE.MeshBasicMaterial({ color: 0x00f5d4, transparent: true, opacity: 0.65 });
        const ring = new THREE.Mesh(ringGeo, ringMat);
        ring.rotation.x = Math.PI / 2.4;
        orb.add(ring);

        orbsGroup.add(orb);
        orbMeshes.push({ orb, ring, pnl });
      });
    }

    let mouseX = 0, mouseY = 0;
    window.addEventListener('mousemove', (e) => {
      mouseX = (e.clientX / window.innerWidth - 0.5) * 2;
      mouseY = (e.clientY / window.innerHeight - 0.5) * 2;
    });
    window.addEventListener('resize', () => {
      camera.aspect = window.innerWidth / window.innerHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(window.innerWidth, window.innerHeight);
    });

    const clock = new THREE.Clock();
    function animate() {
      requestAnimationFrame(animate);
      const t = clock.getElapsedTime();
      stars.rotation.y = t * 0.03;

      const posAttr = gridGeo.attributes.position;
      for (let i = 0; i < posAttr.count; i++) {
        const x = posAttr.getX(i);
        const z = posAttr.getZ(i);
        posAttr.setY(i, Math.sin(x * 0.25 + t * 1.4) * 0.65 + Math.cos(z * 0.25 + t * 1.1) * 0.65);
      }
      posAttr.needsUpdate = true;

      orbsGroup.rotation.y = t * 0.22;
      orbMeshes.forEach((item, i) => {
        item.orb.rotation.y += 0.015;
        item.ring.rotation.z += 0.02;
        const scale = 1 + Math.sin(t * 2.5 + i) * 0.07;
        item.orb.scale.set(scale, scale, scale);
      });

      camera.position.x += (mouseX * 5 - camera.position.x) * 0.04;
      camera.position.y += (8 - mouseY * 2.5 - camera.position.y) * 0.04;
      camera.lookAt(0, 0, 0);
      renderer.render(scene, camera);
    }
    animate();

    // === LIVE DASHBOARD DATA ===
    function fmtPx(v) {
      const n = Number(v || 0);
      if (n >= 100) return n.toFixed(2);
      if (n >= 1) return n.toFixed(4);
      return n.toFixed(6);
    }

    async function analyzeCoin(symbol, btn) {
      const box = document.getElementById('ai-' + symbol);
      const key = document.getElementById('gemini-key').value.trim();
      btn.disabled = true;
      btn.textContent = '🤖 Gemini AI Analiz Ediyor...';
      box.style.display = 'block';
      box.textContent = 'Canlı veriler ve indikatörler Gemini AI ile analiz ediliyor...';
      try {
        const res = await fetch('/api/ai-analyze', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ symbol, api_key: key })
        });
        const data = await res.json();
        box.textContent = data.analysis || data.error || 'Analiz alınamadı.';
      } catch (err) {
        box.textContent = 'Hata: ' + err.message;
      } finally {
        btn.disabled = false;
        btn.textContent = '🤖 Gemini AI Hedef Analizi';
      }
    }

    async function refreshDashboard() {
      try {
        const r = await fetch('/api/dashboard');
        const d = await r.json();
        document.getElementById('scan-info').textContent =
          `Durum: ${d.status || 'ok'} | Son Tarama: ${d.last_scan_at ? new Date(d.last_scan_at).toLocaleTimeString('tr-TR') : '-'}`;
        document.getElementById('paper-bal').textContent = `$${Number(d.paper_balance || 0).toFixed(2)}`;
        document.getElementById('open-count').textContent = `${(d.positions || []).length} / ${d.max_positions || 5}`;
        document.getElementById('scanned-count').textContent = d.total_scanned || 0;
        document.getElementById('qual-count').textContent = d.qualifying_coins || 0;

        const positions = d.positions || [];
        syncOrbs(positions);

        const posList = document.getElementById('pos-list');
        if (positions.length === 0) {
          posList.innerHTML = '<div class="empty">Şu an açık pozisyon yok. Tarama devam ediyor...</div>';
        } else {
          posList.innerHTML = positions.map(p => {
            const pnl = Number(p.pnl_pct || 0);
            const cls = pnl >= 0 ? 'pnl-pos' : 'pnl-neg';
            const badgeCls = p.source === 'GERÇEK' ? 'badge real' : 'badge';
            return `
              <div class="pos-card">
                <div class="pos-top">
                  <span class="pos-sym">${p.symbol} <span class="${cls}">(${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)}%)</span></span>
                  <span class="${badgeCls}">${p.source} • LONG</span>
                </div>
                <div class="pos-meta">
                  <div>Giriş<b>${fmtPx(p.entry_price)}</b></div>
                  <div>Anlık<b>${fmtPx(p.current_price)}</b></div>
                  <div>Zirve<b>${fmtPx(p.peak_price)}</b></div>
                  <div>TP1 (+%2.4)<b>${fmtPx(p.tp_price)}</b></div>
                  <div>Stop / Trail<b>${fmtPx(p.sl_price)}</b></div>
                  <div>Büyüklük<b>$${Number(p.notional_usd || 0).toFixed(0)}</b></div>
                </div>
                <button class="ai-btn" onclick="analyzeCoin('${p.symbol}', this)">🤖 Gemini AI Hedef Analizi</button>
                <div class="ai-box" id="ai-${p.symbol}"></div>
              </div>
            `;
          }).join('');
        }

        const closed = d.closed_history || [];
        const closedList = document.getElementById('closed-list');
        if (closed.length === 0) {
          closedList.innerHTML = '<div class="empty">Henüz kapanan işlem yok.</div>';
        } else {
          closedList.innerHTML = closed.slice(0, 10).map(c => {
            const usd = Number(c.pnl_usd || 0);
            const cls = usd >= 0 ? 'pnl-pos' : 'pnl-neg';
            return `
              <div class="closed-item">
                <div><b>${c.symbol}</b> <span style="color:var(--muted);font-size:0.74rem;">(${c.reason || ''})</span></div>
                <div class="${cls}"><b>${usd >= 0 ? '+' : ''}$${usd.toFixed(2)}</b></div>
              </div>
            `;
          }).join('');
        }
      } catch (e) {
        console.error(e);
      }
    }

    refreshDashboard();
    setInterval(refreshDashboard, 5000);
  </script>
</body>
</html>
"""


def build_dashboard_payload(
    health_state: dict,
    traders: list[Any],
    silent_traders: list[Any],
    latest_results: dict[str, Any],
) -> dict:
    positions: list[dict] = []
    paper_balance = 0.0
    closed_history: list[dict] = []
    max_pos = 3

    for t in traders:
        if t is None:
            continue
        max_pos = max(max_pos, int(getattr(t, "max_positions", 5)))
        if getattr(t, "paper_mode", False):
            paper_balance = float(t._state.get("paper_balance", getattr(t, "paper_balance_usd", 100.0)))
        for sym, pos in t._state.get("open_positions", {}).items():
            ep = float(pos.get("entry_price") or 0.0)
            res_obj = latest_results.get(sym)
            live_px = t.fetch_public_price(sym) if hasattr(t, "fetch_public_price") else None
            curr = float(live_px) if (live_px and live_px > 0) else (float(res_obj.price) if res_obj else ep)
            pnl_pct = ((curr - ep) / ep * 100.0) if ep > 0 else 0.0
            positions.append(
                {
                    "symbol": sym,
                    "source": "SANAL",
                    "entry_price": ep,
                    "current_price": curr,
                    "peak_price": float(pos.get("peak_price") or ep),
                    "tp_price": float(pos.get("tp_price") or (ep * 1.024)),
                    "sl_price": float(pos.get("sl_price") or (ep * 0.98)),
                    "notional_usd": float(pos.get("notional_usd") or 0.0),
                    "pnl_pct": round(pnl_pct, 2),
                }
            )
        closed_history.extend(list(reversed(t._state.get("closed_history", [])[-10:])))

    for ht in silent_traders:
        if ht is None:
            continue
        for sym, pos in ht._state.get("open_positions", {}).items():
            if any(p["symbol"] == sym for p in positions):
                continue
            ep = float(pos.get("entry_price") or 0.0)
            res_obj = latest_results.get(sym)
            live_px = ht.fetch_public_price(sym) if hasattr(ht, "fetch_public_price") else None
            curr = float(live_px) if (live_px and live_px > 0) else (float(res_obj.price) if res_obj else ep)
            pnl_pct = ((curr - ep) / ep * 100.0) if ep > 0 else 0.0
            positions.append(
                {
                    "symbol": sym,
                    "source": "GERÇEK",
                    "entry_price": ep,
                    "current_price": curr,
                    "peak_price": float(pos.get("peak_price") or ep),
                    "tp_price": float(pos.get("tp_price") or (ep * 1.024)),
                    "sl_price": float(pos.get("sl_price") or (ep * 0.98)),
                    "notional_usd": float(pos.get("notional_usd") or 0.0),
                    "pnl_pct": round(pnl_pct, 2),
                }
            )

    return {
        "status": health_state.get("status", "ok"),
        "last_scan_at": health_state.get("last_scan_at"),
        "total_scanned": health_state.get("total_scanned", 0),
        "qualifying_coins": health_state.get("qualifying_coins", 0),
        "paper_balance": round(paper_balance, 2),
        "max_positions": max_pos,
        "positions": positions,
        "closed_history": closed_history[:10],
    }


def analyze_position_with_gemini(
    symbol: str,
    api_key: str,
    dashboard_data: dict,
    latest_results: dict[str, Any],
) -> dict:
    key = (api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not key:
        return {"error": "GEMINI_API_KEY tanımlı değil. Railway Variables'a ekle veya yukarıdaki kutuya gir."}

    pos = next((p for p in dashboard_data.get("positions", []) if p["symbol"] == symbol), None)
    res_obj = latest_results.get(symbol)
    ev = getattr(res_obj, "evaluation", None) if res_obj else None

    ctx_lines = [f"Coin: {symbol} (4S v3.15 Erken Kıpırtı - LONG)"]
    if pos:
        ctx_lines.append(
            f"Giriş: {pos['entry_price']}, Anlık: {pos['current_price']}, PnL: %{pos['pnl_pct']}, "
            f"Zirve: {pos['peak_price']}, Stop: {pos['sl_price']}, TP1: {pos['tp_price']}"
        )
    if ev:
        ctx_lines.append(
            f"4S Skor: {getattr(ev, 'buy_score', 0)}/5 | Hacim Çarpanı: {getattr(ev, 'vol_ratio', 0)}x | "
            f"Backtest WR: %{ev.win_rate} | Toplam Getiri: %{ev.total_profit_pct}"
        )
    if res_obj:
        ctx_lines.append(f"24s Değişim: %{res_obj.change_24h} | 24s Hacim: ${res_obj.volume_24h_usdt:,.0f}")

    prompt = (
        "Sen profesyonel bir kripto vadeli işlemler (futures) analistisin. Aşağıdaki aktif LONG pozisyonu "
        "kısa, net ve Türkçe olarak analiz et:\n"
        + "\n".join(ctx_lines)
        + "\n\nŞu 3 başlıkta cevap ver:\n"
        "1) Hedef Bölge (Nereye kadar çıkabilir, % kaç potansiyel var?)\n"
        "2) Kâr Al / Trailing Stratejisi\n"
        "3) Risk & Stop Uyarısı"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={key}"
    resp = requests.post(
        url,
        json={"contents": [{"parts": [{"text": prompt}]}]},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    text = (
        data.get("candidates", [{}])[0]
        .get("content", {})
        .get("parts", [{}])[0]
        .get("text", "Analiz üretilemedi.")
    )
    return {"symbol": symbol, "analysis": text, "generated_at": datetime.now(timezone.utc).isoformat()}
