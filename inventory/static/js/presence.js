/**
 * REAL-TIME COLLABORATIVE PRESENCE
 * Shows other technicians' cursors and activity in real-time
 */

class PresenceSystem {
  constructor() {
    this.socket = null;
    this.myName = null;
    this.myColor = null;
    this.peers = {}; // { sessionId: { name, color, page, cursor, lastSeen } }
    this.cursors = {}; // DOM elements for remote cursors
    this.container = null;
    this.sidebar = null;
    this.isThrottled = false;
    this.editingLensId = null;

    // Colors for different technicians
    this.colors = [
      '#ff6b6b', '#ffd93d', '#6bcb77', '#4d96ff',
      '#ff922b', '#cc5de8', '#20c997', '#f06595',
      '#74c0fc', '#a9e34b', '#ff8787', '#63e6be'
    ];

    this.init();
  }

  init() {
    // Wait for socket to be available
    if (typeof io === 'undefined') return;

    // Get/create session identity
    this.myName = localStorage.getItem('techName') || this.getAnonymousName();
    this.myColor = localStorage.getItem('presenceColor') || this.colors[Math.floor(Math.random() * this.colors.length)];
    localStorage.setItem('presenceColor', this.myColor);

    // Create cursor container
    this.container = document.createElement('div');
    this.container.id = 'presenceCursorContainer';
    this.container.style.cssText = 'position:fixed;top:0;left:0;width:100%;height:100%;pointer-events:none;z-index:8000;overflow:hidden;';
    document.body.appendChild(this.container);

    // Create sidebar
    this.createSidebar();

    // Connect to socket
    this.socket = io();
    this.setupSocketHandlers();

    // Track mouse movement (throttled)
    document.addEventListener('mousemove', (e) => this.onMouseMove(e));

    // Track page focus
    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        this.sendPresence({ status: 'away' });
      } else {
        this.sendPresence({ status: 'active' });
      }
    });

    // Send initial presence
    setTimeout(() => {
      this.sendPresence({ status: 'active' });
    }, 500);

    // Periodic heartbeat
    setInterval(() => {
      this.sendPresence({ status: document.hidden ? 'away' : 'active' });
      this.cleanupStalePeers();
    }, 10000);

    // Track lens editing
    this.trackLensEditing();
  }

  getAnonymousName() {
    const adjectives = ['Swift', 'Keen', 'Sharp', 'Bright', 'Steady', 'Quick', 'Bold', 'Calm'];
    const nouns = ['Technician', 'Optician', 'Specialist', 'Expert', 'Pro', 'Ace', 'Guru', 'Wizard'];
    const adj = adjectives[Math.floor(Math.random() * adjectives.length)];
    const noun = nouns[Math.floor(Math.random() * nouns.length)];
    const name = adj + ' ' + noun;
    localStorage.setItem('techName', name);
    return name;
  }

  createSidebar() {
    // Online presence indicator (bottom-right floating pill)
    this.presencePill = document.createElement('div');
    this.presencePill.id = 'presencePill';
    this.presencePill.style.cssText = `
      position: fixed;
      bottom: 20px;
      right: 20px;
      background: rgba(15, 15, 25, 0.95);
      border: 1px solid rgba(99, 102, 241, 0.4);
      border-radius: 12px;
      padding: 10px 14px;
      z-index: 7999;
      font-family: 'Inter', sans-serif;
      font-size: 12px;
      color: #e0e0ff;
      min-width: 160px;
      backdrop-filter: blur(10px);
      box-shadow: 0 4px 20px rgba(0,0,0,0.5);
      transition: all 0.3s ease;
    `;
    this.presencePill.innerHTML = `
      <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;border-bottom:1px solid rgba(255,255,255,0.08);padding-bottom:8px">
        <div style="width:8px;height:8px;border-radius:50%;background:#4ade80;animation:presence-pulse 2s infinite"></div>
        <span style="font-weight:600;font-size:11px;color:#a5b4fc;letter-spacing:1px;text-transform:uppercase">Live Presence</span>
      </div>
      <div id="presenceList" style="display:flex;flex-direction:column;gap:6px">
        <div style="color:#4b5563;font-size:11px">Only you online</div>
      </div>
      <style>
        @keyframes presence-pulse {
          0%,100%{opacity:1;box-shadow:0 0 4px rgba(74,222,128,0.4)}
          50%{opacity:0.6;box-shadow:0 0 12px rgba(74,222,128,0.8)}
        }
        .presence-peer {
          display:flex;align-items:center;gap:8px;padding:4px 6px;border-radius:6px;
          transition:background 0.2s;cursor:default;
        }
        .presence-peer:hover{background:rgba(255,255,255,0.05)}
        .presence-avatar{
          width:22px;height:22px;border-radius:50%;
          display:flex;align-items:center;justify-content:center;
          font-size:10px;font-weight:700;color:#000;flex-shrink:0;
        }
        .presence-info{flex:1;overflow:hidden}
        .presence-name{font-size:11px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .presence-page{font-size:10px;color:#6b7280;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
        .presence-dot{width:6px;height:6px;border-radius:50%;flex-shrink:0}
      </style>
    `;
    document.body.appendChild(this.presencePill);

    // My own avatar indicator (top-right, below navbar)
    this.myIndicator = document.createElement('div');
    this.myIndicator.id = 'myPresenceIndicator';
    this.myIndicator.style.cssText = `
      position:fixed;
      top:60px;
      right:20px;
      display:flex;
      align-items:center;
      gap:8px;
      background:rgba(15,15,25,0.9);
      border:1px solid rgba(99,102,241,0.3);
      border-radius:20px;
      padding:4px 10px 4px 4px;
      z-index:7998;
      font-size:11px;
      color:#a5b4fc;
      cursor:pointer;
    `;
    this.myIndicator.innerHTML = `
      <div style="width:24px;height:24px;border-radius:50%;background:${this.myColor};display:flex;align-items:center;justify-content:center;font-size:10px;font-weight:700;color:#000">
        ${this.myName.charAt(0)}
      </div>
      <span>${this.myName}</span>
      <span style="color:#4b5563">(you)</span>
    `;
    this.myIndicator.onclick = () => this.showNameDialog();
    document.body.appendChild(this.myIndicator);
  }

  showNameDialog() {
    const name = prompt('Change your display name:', this.myName);
    if (name && name.trim()) {
      this.myName = name.trim().substring(0, 20);
      localStorage.setItem('techName', this.myName);

      // Update indicator
      this.myIndicator.querySelector('div').textContent = this.myName.charAt(0);
      this.myIndicator.querySelectorAll('span')[0].textContent = this.myName;

      this.sendPresence({ status: 'active' });
    }
  }

  setupSocketHandlers() {
    this.socket.on('presence_update', (data) => {
      if (data.session_id === this.socket.id) return; // ignore own updates

      if (data.status === 'disconnected') {
        this.removePeer(data.session_id);
      } else {
        this.updatePeer(data);
      }
    });

    this.socket.on('cursor_update', (data) => {
      if (data.session_id === this.socket.id) return;
      this.updateCursor(data);
    });

    this.socket.on('conflict_alert', (data) => {
      this.showConflictAlert(data);
    });

    this.socket.on('presence_list', (peers) => {
      // Bulk update on connection
      Object.values(peers).forEach(peer => {
        if (peer.session_id !== this.socket.id) {
          this.updatePeer(peer);
        }
      });
    });

    this.socket.on('activity_toast', (data) => {
      if (data.session_id !== this.socket.id) {
        this.showActivityToast(data.name, data.message, data.color);
      }
    });

    this.socket.on('disconnect', () => {
      Object.keys(this.peers).forEach(id => this.removePeer(id));
    });
  }

  sendPresence(extra = {}) {
    if (!this.socket) return;

    const pageName = this.getPageName();

    this.socket.emit('presence', {
      name: this.myName,
      color: this.myColor,
      page: pageName,
      page_url: window.location.pathname,
      ...extra
    });
  }

  getPageName() {
    const path = window.location.pathname;
    const map = {
      '/': 'Dashboard',
      '/jobs': 'Job Queue',
      '/stock-exchange': 'Stock Exchange',
      '/neural-brain': 'Neural Brain',
      '/analytics': 'Analytics',
      '/forecast': 'Forecasting',
      '/mission-control': 'Mission Control',
      '/oracle': 'Oracle AI',
      '/leaderboard': 'Leaderboard',
      '/constellation': 'Constellation',
      '/dna-lab': 'DNA Lab',
      '/drawer-map': 'Drawer Map',
    };

    // Check for pattern matches
    if (path.match(/\/edit\/\d+/)) return 'Editing Lens';
    if (path.match(/\/history\/\d+/)) return 'Lens History';
    if (path.match(/\/jobs\/\d+/)) return 'Job Detail';

    return map[path] || path.split('/').pop() || 'Unknown';
  }

  onMouseMove(e) {
    if (this.isThrottled) return;
    this.isThrottled = true;

    setTimeout(() => {
      this.isThrottled = false;
    }, 50); // 20fps max

    const xPct = e.clientX / window.innerWidth;
    const yPct = e.clientY / window.innerHeight;

    if (this.socket) {
      this.socket.emit('cursor_move', {
        x: xPct,
        y: yPct,
        name: this.myName,
        color: this.myColor,
      });
    }
  }

  updatePeer(data) {
    this.peers[data.session_id] = {
      ...data,
      lastSeen: Date.now(),
    };
    this.renderPresenceList();
  }

  removePeer(sessionId) {
    delete this.peers[sessionId];

    // Remove cursor
    if (this.cursors[sessionId]) {
      this.cursors[sessionId].remove();
      delete this.cursors[sessionId];
    }

    this.renderPresenceList();
  }

  cleanupStalePeers() {
    const cutoff = Date.now() - 30000; // 30 seconds
    Object.keys(this.peers).forEach(id => {
      if (this.peers[id].lastSeen < cutoff) {
        this.removePeer(id);
      }
    });
  }

  updateCursor(data) {
    let cursor = this.cursors[data.session_id];

    if (!cursor) {
      cursor = document.createElement('div');
      cursor.style.cssText = `
        position: fixed;
        pointer-events: none;
        z-index: 7990;
        transition: left 0.08s linear, top 0.08s linear;
        transform: translate(-2px, -2px);
      `;
      cursor.innerHTML = `
        <svg width="18" height="22" viewBox="0 0 18 22" fill="none" xmlns="http://www.w3.org/2000/svg">
          <path d="M0 0L18 7L10 10L7 18L0 0Z" fill="${data.color}" stroke="rgba(0,0,0,0.4)" stroke-width="0.5"/>
        </svg>
        <div style="
          background:${data.color};
          color:#000;
          padding:2px 8px;
          border-radius:4px;
          font-size:10px;
          font-weight:700;
          white-space:nowrap;
          margin-top:2px;
          margin-left:10px;
          font-family:Inter,sans-serif;
          box-shadow:0 2px 8px rgba(0,0,0,0.3);
        ">${data.name}</div>
      `;
      this.container.appendChild(cursor);
      this.cursors[data.session_id] = cursor;
    }

    // Update position
    cursor.style.left = (data.x * window.innerWidth) + 'px';
    cursor.style.top = (data.y * window.innerHeight) + 'px';

    // Update peer last-seen timestamp
    if (this.peers[data.session_id]) {
      this.peers[data.session_id].lastSeen = Date.now();
    }
  }

  renderPresenceList() {
    const list = document.getElementById('presenceList');
    if (!list) return;

    const peers = Object.values(this.peers);

    if (peers.length === 0) {
      list.innerHTML = '<div style="color:#4b5563;font-size:11px">Only you online</div>';
      return;
    }

    list.innerHTML = peers.map(peer => {
      const initials = peer.name ? peer.name.split(' ').map(w => w[0]).join('').substring(0, 2) : '?';
      const isAway = peer.status === 'away';
      return `
        <div class="presence-peer" title="${peer.name} - ${peer.page || 'Unknown page'}">
          <div class="presence-avatar" style="background:${peer.color || '#888'}">${initials}</div>
          <div class="presence-info">
            <div class="presence-name" style="color:${peer.color || '#e0e0ff'}">${peer.name || 'Anonymous'}</div>
            <div class="presence-page">${peer.page || 'Unknown'}</div>
          </div>
          <div class="presence-dot" style="background:${isAway ? '#6b7280' : '#4ade80'}"></div>
        </div>
      `;
    }).join('');
  }

  showConflictAlert(data) {
    const toast = document.createElement('div');
    toast.style.cssText = `
      position:fixed;
      top:80px;
      left:50%;
      transform:translateX(-50%);
      background:#1a0000;
      border:2px solid #ff4444;
      border-radius:10px;
      padding:12px 20px;
      z-index:9999;
      font-family:Inter,sans-serif;
      font-size:13px;
      color:#ff8888;
      text-align:center;
      box-shadow:0 4px 20px rgba(255,0,0,0.3);
      animation:slideDown 0.3s ease;
    `;
    toast.innerHTML = `
      <div style="font-weight:700;margin-bottom:4px">Editing Conflict</div>
      <div><strong style="color:${data.color}">${data.name}</strong> is also editing this lens!</div>
    `;
    document.body.appendChild(toast);
    setTimeout(() => toast.remove(), 5000);
  }

  showActivityToast(name, message, color) {
    let toastContainer = document.getElementById('activityToasts');
    if (!toastContainer) {
      toastContainer = document.createElement('div');
      toastContainer.id = 'activityToasts';
      toastContainer.style.cssText = `
        position:fixed;
        bottom:90px;
        right:20px;
        z-index:7997;
        display:flex;
        flex-direction:column-reverse;
        gap:8px;
        max-width:280px;
      `;
      document.body.appendChild(toastContainer);
    }

    const toast = document.createElement('div');
    toast.style.cssText = `
      background:rgba(15,15,25,0.95);
      border:1px solid ${color || '#4b5563'};
      border-left:3px solid ${color || '#4b5563'};
      border-radius:8px;
      padding:8px 12px;
      font-family:Inter,sans-serif;
      font-size:11px;
      color:#e0e0ff;
      animation:slideInRight 0.3s ease;
      opacity:1;
      transition:opacity 0.5s;
    `;
    toast.innerHTML = `<strong style="color:${color}">${name}</strong> ${message}`;
    toastContainer.appendChild(toast);

    setTimeout(() => {
      toast.style.opacity = '0';
      setTimeout(() => toast.remove(), 500);
    }, 4000);
  }

  trackLensEditing() {
    // Watch for lens edit pages
    const path = window.location.pathname;
    const editMatch = path.match(/\/edit\/(\d+)/);
    const adjustMatch = path.match(/\/adjust\/(\d+)/);

    if (editMatch || adjustMatch) {
      const lensId = (editMatch || adjustMatch)[1];
      this.editingLensId = lensId;

      if (this.socket) {
        this.socket.emit('editing_lens', {
          lens_id: lensId,
          name: this.myName,
          color: this.myColor,
        });
      }
    }

    // Notify others when you adjust inventory
    document.querySelectorAll('form[action*="/adjust/"]').forEach(form => {
      form.addEventListener('submit', () => {
        const lensId = form.action.match(/\/adjust\/(\d+)/)?.[1];
        if (lensId && this.socket) {
          this.socket.emit('activity', {
            message: `adjusted inventory in drawer`,
            lens_id: lensId,
          });
        }
      });
    });
  }

  // Broadcast activity (call this from other parts of the app)
  broadcastActivity(message) {
    if (this.socket) {
      this.socket.emit('activity', { message });
    }
  }
}

// Auto-init
document.addEventListener('DOMContentLoaded', () => {
  // Only init if socket.io is available
  if (typeof io !== 'undefined') {
    window.presenceSystem = new PresenceSystem();
  }
});

// CSS animations
const style = document.createElement('style');
style.textContent = `
  @keyframes slideDown {
    from { transform: translateX(-50%) translateY(-20px); opacity: 0; }
    to { transform: translateX(-50%) translateY(0); opacity: 1; }
  }
  @keyframes slideInRight {
    from { transform: translateX(20px); opacity: 0; }
    to { transform: translateX(0); opacity: 1; }
  }
`;
document.head.appendChild(style);
