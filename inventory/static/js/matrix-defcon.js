/**
 * MATRIX DEFCON EMERGENCY MODE
 * Triggered when lab hits DEFCON 1 (critical stockout)
 * Press Ctrl+Shift+D to manually toggle
 */

class MatrixDefcon {
  constructor() {
    this.active = false;
    this.canvas = null;
    this.ctx = null;
    this.animFrame = null;
    this.columns = [];
    this.criticalLenses = [];
    this.checkInterval = null;
    this.alarmAudio = null;
    this.currentDefcon = 5;

    this.init();
  }

  init() {
    // Create canvas for matrix rain
    this.canvas = document.createElement('canvas');
    this.canvas.id = 'matrixCanvas';
    this.canvas.style.cssText = `
      position: fixed;
      top: 0; left: 0;
      width: 100vw; height: 100vh;
      z-index: 9000;
      pointer-events: none;
      display: none;
    `;
    document.body.appendChild(this.canvas);
    this.ctx = this.canvas.getContext('2d');

    // Create overlay panel
    this.overlay = document.createElement('div');
    this.overlay.id = 'matrixOverlay';
    this.overlay.style.cssText = `
      position: fixed;
      top: 0; left: 0; right: 0; bottom: 0;
      z-index: 9001;
      display: none;
      pointer-events: none;
    `;
    this.overlay.innerHTML = this.buildOverlayHTML();
    document.body.appendChild(this.overlay);

    // Keyboard shortcut
    document.addEventListener('keydown', (e) => {
      if (e.ctrlKey && e.shiftKey && e.key === 'D') {
        e.preventDefault();
        this.toggle();
      }
      if (e.key === 'Escape' && this.active) {
        this.deactivate();
      }
    });

    // Check DEFCON periodically
    this.startMonitoring();

    // Dismiss button
    document.addEventListener('click', (e) => {
      if (e.target.id === 'matrixDismissBtn') this.deactivate();
      if (e.target.id === 'matrixReorderBtn') window.location.href = '/purchase-orders/suggested';
      if (e.target.id === 'matrixAutopilotBtn') {
        fetch('/api/autopilot/run', { method: 'POST' })
          .then(r => r.json())
          .then(d => {
            alert('AUTOPILOT ENGAGED: ' + (d.message || 'Reorders initiated'));
            this.deactivate();
          });
      }
    });
  }

  buildOverlayHTML() {
    return `
      <style>
        #matrixEmergencyPanel {
          position: fixed;
          top: 50%;
          left: 50%;
          transform: translate(-50%, -50%);
          width: min(700px, 90vw);
          background: rgba(0, 5, 0, 0.95);
          border: 2px solid #00ff00;
          box-shadow: 0 0 60px rgba(0, 255, 0, 0.4), inset 0 0 30px rgba(0, 255, 0, 0.05);
          font-family: 'Courier New', monospace;
          color: #00ff00;
          z-index: 9002;
          pointer-events: all;
          padding: 0;
          overflow: hidden;
        }

        #matrixEmergencyPanel .panel-header {
          background: #00ff00;
          color: #000;
          padding: 12px 20px;
          display: flex;
          justify-content: space-between;
          align-items: center;
        }

        #matrixEmergencyPanel .panel-title {
          font-size: 20px;
          font-weight: 900;
          letter-spacing: 4px;
        }

        #matrixEmergencyPanel .panel-body {
          padding: 20px;
        }

        #matrixEmergencyPanel .defcon-display {
          text-align: center;
          margin: 10px 0 20px;
        }

        #matrixEmergencyPanel .defcon-number {
          font-size: 96px;
          font-weight: 900;
          color: #ff0000;
          text-shadow: 0 0 30px rgba(255, 0, 0, 0.8), 0 0 60px rgba(255, 0, 0, 0.4);
          line-height: 1;
          animation: defcon-pulse 0.5s infinite;
        }

        @keyframes defcon-pulse {
          0%, 100% { opacity: 1; transform: scale(1); }
          50% { opacity: 0.7; transform: scale(0.98); }
        }

        #matrixEmergencyPanel .defcon-label {
          font-size: 14px;
          letter-spacing: 6px;
          color: #ff0000;
          margin-top: 5px;
        }

        #matrixEmergencyPanel .critical-list {
          max-height: 180px;
          overflow-y: auto;
          margin: 15px 0;
          border: 1px solid #003300;
          background: rgba(0, 10, 0, 0.5);
        }

        #matrixEmergencyPanel .critical-item {
          display: flex;
          justify-content: space-between;
          align-items: center;
          padding: 8px 12px;
          border-bottom: 1px solid #001500;
          font-size: 12px;
        }

        #matrixEmergencyPanel .critical-item.zero-stock {
          background: rgba(255, 0, 0, 0.08);
          color: #ff4444;
        }

        #matrixEmergencyPanel .critical-item.low-stock {
          background: rgba(255, 102, 0, 0.06);
          color: #ff9900;
        }

        #matrixEmergencyPanel .critical-drawer {
          background: #003300;
          color: #00ff00;
          padding: 2px 8px;
          font-size: 11px;
          border: 1px solid #00ff00;
        }

        #matrixEmergencyPanel .action-row {
          display: flex;
          gap: 10px;
          margin-top: 20px;
        }

        #matrixEmergencyPanel .matrix-btn {
          flex: 1;
          padding: 12px;
          background: #000;
          color: #00ff00;
          border: 1px solid #00ff00;
          font-family: 'Courier New', monospace;
          font-weight: bold;
          font-size: 12px;
          letter-spacing: 2px;
          cursor: pointer;
          text-transform: uppercase;
          transition: all 0.2s;
        }

        #matrixEmergencyPanel .matrix-btn:hover {
          background: #00ff00;
          color: #000;
          box-shadow: 0 0 20px rgba(0, 255, 0, 0.5);
        }

        #matrixEmergencyPanel .matrix-btn.danger {
          color: #ff0000;
          border-color: #ff0000;
        }

        #matrixEmergencyPanel .matrix-btn.danger:hover {
          background: #ff0000;
          color: #000;
        }

        #matrixEmergencyPanel .matrix-btn.dismiss {
          color: #666;
          border-color: #666;
        }

        #matrixEmergencyPanel .countdown-bar {
          height: 3px;
          background: #001500;
          margin-top: 15px;
        }

        #matrixEmergencyPanel .countdown-fill {
          height: 100%;
          background: #ff0000;
          animation: countdown-anim 30s linear forwards;
        }

        @keyframes countdown-anim {
          0% { width: 100%; }
          100% { width: 0%; }
        }

        #matrixEmergencyPanel .status-line {
          font-size: 11px;
          color: #006600;
          border-top: 1px solid #002200;
          padding: 8px 20px;
          text-align: center;
          letter-spacing: 1px;
        }

        .matrix-scan-line {
          position: fixed;
          top: 0;
          left: 0;
          right: 0;
          height: 3px;
          background: linear-gradient(90deg, transparent, rgba(0,255,0,0.4), transparent);
          animation: scan-line 3s linear infinite;
          z-index: 9003;
          pointer-events: none;
          display: none;
        }

        @keyframes scan-line {
          0% { top: 0; }
          100% { top: 100vh; }
        }

        .matrix-vignette {
          position: fixed;
          inset: 0;
          background: radial-gradient(ellipse at center, transparent 40%, rgba(0,20,0,0.7) 100%);
          z-index: 8999;
          pointer-events: none;
          display: none;
        }

        #defconIndicator {
          position: fixed;
          top: 70px;
          right: 20px;
          background: rgba(0,0,0,0.8);
          border: 1px solid #ff0000;
          padding: 4px 10px;
          font-family: 'Courier New', monospace;
          font-size: 11px;
          color: #ff0000;
          z-index: 100;
          cursor: pointer;
          display: none;
          animation: defcon-border-pulse 1s infinite;
        }

        @keyframes defcon-border-pulse {
          0%, 100% { border-color: #ff0000; box-shadow: 0 0 5px rgba(255,0,0,0.3); }
          50% { border-color: #ff6666; box-shadow: 0 0 15px rgba(255,0,0,0.6); }
        }
      </style>

      <div class="matrix-vignette" id="matrixVignette"></div>
      <div class="matrix-scan-line" id="matrixScanLine"></div>

      <div id="matrixEmergencyPanel">
        <div class="panel-header">
          <div class="panel-title">&#x2620; DEFCON EMERGENCY PROTOCOL &#x2620;</div>
          <div style="font-size:11px">OPTILAB CRITICAL ALERT SYSTEM</div>
        </div>
        <div class="panel-body">
          <div class="defcon-display">
            <div class="defcon-number" id="matrixDefconNum">1</div>
            <div class="defcon-label">CRITICAL STOCKOUT ALERT</div>
          </div>

          <div style="font-size:12px;color:#00aa00;margin-bottom:10px;text-align:center">
            &#x25BC; CRITICAL INVENTORY STATUS &#x25BC;
          </div>

          <div class="critical-list" id="matrixCriticalList">
            <div style="padding:20px;text-align:center;color:#006600">Loading critical items...</div>
          </div>

          <div class="action-row">
            <button class="matrix-btn danger" id="matrixReorderBtn">&#x26A1; EMERGENCY REORDER</button>
            <button class="matrix-btn" id="matrixAutopilotBtn">&#x1F916; ENGAGE AUTOPILOT</button>
            <button class="matrix-btn dismiss" id="matrixDismissBtn">&#x2717; DISMISS</button>
          </div>

          <div class="countdown-bar"><div class="countdown-fill" id="matrixCountdownFill"></div></div>
        </div>
        <div class="status-line" id="matrixStatusLine">
          MONITORING ACTIVE // DEFCON STATUS: CRITICAL // PRESS ESC TO DISMISS
        </div>
      </div>
    `;
  }

  startMonitoring() {
    const check = async () => {
      try {
        const resp = await fetch('/api/defcon');
        const data = await resp.json();
        const level = data.level || 5;

        if (level !== this.currentDefcon) {
          this.currentDefcon = level;
          this.updateDefconIndicator(level);
        }

        if (level === 1 && !this.active) {
          this.activate(data);
        }
      } catch (e) {
        // Silent fail
      }
    };

    check(); // Check immediately
    this.checkInterval = setInterval(check, 30000); // Every 30s
  }

  updateDefconIndicator(level) {
    let indicator = document.getElementById('defconIndicator');
    if (!indicator) {
      indicator = document.createElement('div');
      indicator.id = 'defconIndicator';
      indicator.onclick = () => this.toggle();
      document.body.appendChild(indicator);
    }

    const colors = { 1: '#ff0000', 2: '#ff4400', 3: '#ff8800', 4: '#ffcc00', 5: '#00ff88' };
    const labels = { 1: '&#x2620; DEFCON 1', 2: '&#x26A0; DEFCON 2', 3: '&#x26A1; DEFCON 3', 4: '&#x25CE; DEFCON 4', 5: '&#x2713; DEFCON 5' };

    indicator.style.color = colors[level] || '#888';
    indicator.style.borderColor = colors[level] || '#888';
    indicator.innerHTML = labels[level] || `DEFCON ${level}`;
    indicator.style.display = level <= 3 ? 'block' : 'none';

    if (level === 1) {
      indicator.style.animation = 'defcon-border-pulse 0.3s infinite';
    }
  }

  async activate(defconData) {
    if (this.active) return;
    this.active = true;

    // Fetch critical lenses
    try {
      const resp = await fetch('/api/lenses?low_stock=true');
      const data = await resp.json();
      this.criticalLenses = data.lenses || [];
    } catch (e) {
      this.criticalLenses = [];
    }

    // Also get from defcon data if available
    if (defconData && defconData.critical_items) {
      this.criticalLenses = defconData.critical_items;
    }

    // Show elements
    this.canvas.style.display = 'block';
    this.overlay.style.display = 'block';
    document.getElementById('matrixVignette').style.display = 'block';
    document.getElementById('matrixScanLine').style.display = 'block';

    // Resize canvas
    this.resizeCanvas();
    window.addEventListener('resize', () => this.resizeCanvas());

    // Start matrix rain
    this.initMatrix();
    this.animate();

    // Populate critical list
    this.updateCriticalList();

    // Reset countdown bar animation
    const fill = document.getElementById('matrixCountdownFill');
    if (fill) {
      fill.style.animation = 'none';
      fill.offsetHeight; // Force reflow
      fill.style.animation = 'countdown-anim 30s linear forwards';
    }

    // Play alarm sound (if sound system available)
    if (window.SoundSystem) {
      window.SoundSystem.play('alarm');
    } else {
      this.playAlarm();
    }

    // Add body class for page tinting
    document.body.classList.add('defcon-active');

    // Update status
    document.getElementById('matrixDefconNum').textContent = this.currentDefcon;

    // Auto-dismiss after 60 seconds
    this.autoDismissTimer = setTimeout(() => this.deactivate(), 60000);
  }

  deactivate() {
    if (!this.active) return;
    this.active = false;

    this.canvas.style.display = 'none';
    this.overlay.style.display = 'none';
    document.getElementById('matrixVignette').style.display = 'none';
    document.getElementById('matrixScanLine').style.display = 'none';

    if (this.animFrame) {
      cancelAnimationFrame(this.animFrame);
      this.animFrame = null;
    }

    document.body.classList.remove('defcon-active');

    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
    }
  }

  toggle() {
    if (this.active) {
      this.deactivate();
    } else {
      this.activate({ level: this.currentDefcon });
    }
  }

  updateCriticalList() {
    const list = document.getElementById('matrixCriticalList');
    if (!list) return;

    fetch('/api/lenses')
      .then(r => r.json())
      .then(data => {
        const lenses = (data.lenses || []).filter(l => l.quantity <= l.reorder_point);

        if (lenses.length === 0) {
          list.innerHTML = '<div style="padding:15px;text-align:center;color:#006600">No critical items detected</div>';
          return;
        }

        list.innerHTML = lenses.slice(0, 10).map(l => {
          const isZero = l.quantity === 0;
          const cls = isZero ? 'zero-stock' : 'low-stock';
          const status = isZero ? '&#x2B1B; OUT OF STOCK' : `&#x26A0; ${l.quantity} LEFT`;
          return `
            <div class="critical-item ${cls}">
              <div>
                <div style="font-weight:bold;font-size:13px">${l.material}</div>
                <div style="font-size:10px;opacity:0.7">${l.power_min} to ${l.power_max} D</div>
              </div>
              <div style="text-align:right">
                <div style="font-weight:bold">${status}</div>
                <div class="critical-drawer">${l.drawer_location || '??'}</div>
              </div>
            </div>
          `;
        }).join('');
      })
      .catch(() => {
        list.innerHTML = '<div style="padding:15px;text-align:center;color:#660000">ERROR FETCHING INVENTORY</div>';
      });
  }

  resizeCanvas() {
    this.canvas.width = window.innerWidth;
    this.canvas.height = window.innerHeight;
    this.initMatrix();
  }

  initMatrix() {
    const fontSize = 14;
    const cols = Math.floor(this.canvas.width / fontSize);
    this.columns = Array(cols).fill(1);
    this.fontSize = fontSize;

    // Characters: mix of matrix symbols and lens data
    this.chars = 'DEFCON1CRITICALSTOCKOUTEMERGENCYREORDERポリカ-39TRVXHI60HI67CR39POLY0123456789ABCDEF@#$%^&*!><';
  }

  animate() {
    const draw = () => {
      if (!this.active) return;

      const ctx = this.ctx;
      const canvas = this.canvas;

      // Fade effect
      ctx.fillStyle = 'rgba(0, 5, 0, 0.05)';
      ctx.fillRect(0, 0, canvas.width, canvas.height);

      // Random green chars
      for (let i = 0; i < this.columns.length; i++) {
        const char = this.chars[Math.floor(Math.random() * this.chars.length)];
        const x = i * this.fontSize;
        const y = this.columns[i] * this.fontSize;

        // Vary brightness - some chars brighter
        const brightness = Math.random() > 0.98 ? 255 : Math.random() > 0.9 ? 180 : 100;
        ctx.fillStyle = `rgba(0, ${brightness}, 0, 1)`;
        ctx.font = `${this.fontSize}px Courier New`;
        ctx.fillText(char, x, y);

        // Bright head
        if (Math.random() > 0.975) {
          ctx.fillStyle = 'rgba(200, 255, 200, 0.9)';
          ctx.fillText(char, x, y);
        }

        // Reset column
        if (y > canvas.height && Math.random() > 0.975) {
          this.columns[i] = 0;
        }

        this.columns[i]++;
      }

      this.animFrame = requestAnimationFrame(draw);
    };

    this.animFrame = requestAnimationFrame(draw);
  }

  playAlarm() {
    try {
      const AudioContext = window.AudioContext || window.webkitAudioContext;
      if (!AudioContext) return;
      const ac = new AudioContext();

      // Create a simple alarm sound
      const beep = (freq, start, duration) => {
        const osc = ac.createOscillator();
        const gain = ac.createGain();
        osc.connect(gain);
        gain.connect(ac.destination);
        osc.frequency.setValueAtTime(freq, ac.currentTime + start);
        gain.gain.setValueAtTime(0.15, ac.currentTime + start);
        gain.gain.exponentialRampToValueAtTime(0.001, ac.currentTime + start + duration);
        osc.start(ac.currentTime + start);
        osc.stop(ac.currentTime + start + duration);
      };

      // Alarm pattern
      [0, 0.3, 0.6, 1.0, 1.3, 1.6].forEach(t => {
        beep(880, t, 0.2);
        beep(660, t + 0.1, 0.2);
      });
    } catch (e) {
      // Audio not available
    }
  }
}

// Initialize on DOM ready
document.addEventListener('DOMContentLoaded', () => {
  window.matrixDefcon = new MatrixDefcon();
});
