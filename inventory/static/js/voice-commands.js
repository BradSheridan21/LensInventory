/**
 * OptiLab Voice Command System
 * Uses Web Speech API - fully browser-native, no backend for recognition
 */

class VoiceCommandSystem {
  constructor() {
    this.recognition = null;
    this.synthesis = window.speechSynthesis;
    this.isListening = false;
    this.isSupported = 'webkitSpeechRecognition' in window || 'SpeechRecognition' in window;
    this.history = JSON.parse(localStorage.getItem('voice_history') || '[]');
    this.wakeWords = ['hey lens', 'optilab', 'hey lab'];
    this.alwaysOn = false; // wake word mode vs push-to-talk
    this.initRecognition();
  }

  initRecognition() {
    if (!this.isSupported) return;

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.recognition = new SpeechRecognition();
    this.recognition.continuous = false;
    this.recognition.interimResults = true;
    this.recognition.lang = 'en-US';
    this.recognition.maxAlternatives = 3;

    this.recognition.onstart = () => {
      this.isListening = true;
      this.updateUI('listening');
    };

    this.recognition.onresult = (event) => {
      const results = event.results[event.results.length - 1];
      const transcript = results[0].transcript.trim().toLowerCase();
      const isFinal = results.isFinal;

      // Show interim results
      this.showTranscript(transcript, isFinal ? 'final' : 'interim');

      if (isFinal) {
        this.processTranscript(transcript);
      }
    };

    this.recognition.onerror = (event) => {
      console.warn('Voice recognition error:', event.error);
      if (event.error !== 'no-speech' && event.error !== 'aborted') {
        this.showFeedback('Voice error: ' + event.error, 'error');
      }
      this.updateUI('idle');
      this.isListening = false;
    };

    this.recognition.onend = () => {
      this.isListening = false;
      this.updateUI('idle');
      // Restart if in always-on mode
      if (this.alwaysOn) {
        setTimeout(() => this.startListening(), 500);
      }
    };
  }

  processTranscript(transcript) {
    // Check wake words in always-on mode
    if (this.alwaysOn) {
      const hasWakeWord = this.wakeWords.some(w => transcript.includes(w));
      if (!hasWakeWord) return;
      // Strip wake word
      this.wakeWords.forEach(w => { transcript = transcript.replace(w, '').trim(); });
    }

    const parsed = this.parseCommand(transcript);
    if (parsed) {
      this.addToHistory(transcript, parsed);
      this.executeCommand(parsed);
    } else {
      this.showFeedback('Command not recognized. Say "help" for commands.', 'error');
      this.speak('Command not recognized. Try saying help for a list of commands.');
    }
  }

  parseCommand(transcript) {
    transcript = transcript.toLowerCase().trim();

    // HELP
    if (/^help$|show commands|what can (you|i)|commands/.test(transcript)) {
      return { action: 'help' };
    }

    // NAVIGATION: "go to analytics", "open jobs", "show forecast"
    const navMatch = transcript.match(/(?:go to|open|show|navigate to|take me to)\s+(.+)/);
    if (navMatch) {
      const dest = navMatch[1].trim();
      const navMap = {
        'home': '/', 'inventory': '/', 'dashboard': '/',
        'analytics': '/analytics', 'analysis': '/analytics',
        'forecast': '/forecast', 'forecasting': '/forecast',
        'jobs': '/jobs', 'job queue': '/jobs',
        'new job': '/jobs/new', 'create job': '/jobs/new',
        'low stock': '/low-stock', 'low-stock': '/low-stock',
        'health': '/health', 'health dashboard': '/health',
        'drawer map': '/drawer-map', 'drawers': '/drawer-map',
        'labels': '/labels',
        'waste': '/waste', 'waste log': '/waste',
        'suppliers': '/suppliers',
        'orders': '/purchase-orders', 'purchase orders': '/purchase-orders',
        'tools': '/tools',
        'leaderboard': '/leaderboard',
        'mission control': '/mission-control', 'war room': '/mission-control',
        'shift log': '/shift-log', 'shift': '/shift-log/today',
        'notifications': '/notifications',
        'technicians': '/technicians',
        'search': '/search',
      };
      for (const [key, url] of Object.entries(navMap)) {
        if (dest.includes(key)) {
          return { action: 'navigate', url, label: key };
        }
      }
    }

    // ADD/RECEIVE STOCK: "receive 10 at A1", "add 5 to drawer B3"
    const receiveMatch = transcript.match(/(?:receive|add|restock|got|received?)\s+(\d+)\s+(?:units?\s+)?(?:at|to|in|drawer|for)?\s+([a-z]\d+)/i);
    if (receiveMatch) {
      return { action: 'receive', quantity: parseInt(receiveMatch[1]), drawer: receiveMatch[2].toUpperCase() };
    }

    // PULL/REMOVE STOCK: "pull 3 from A1", "remove 2 from drawer B2", "use 1 from C4"
    const pullMatch = transcript.match(/(?:pull|remove|use|take|deduct|subtract)\s+(\d+)\s+(?:units?\s+)?(?:from\s+)?(?:drawer\s+)?([a-z]\d+)/i);
    if (pullMatch) {
      return { action: 'pull', quantity: parseInt(pullMatch[1]), drawer: pullMatch[2].toUpperCase() };
    }

    // CHECK DRAWER: "check A1", "what's in drawer B3", "status of C2"
    const checkMatch = transcript.match(/(?:check|what(?:'s| is) in|status of|show|how many in)\s+(?:drawer\s+)?([a-z]\d+)/i);
    if (checkMatch) {
      return { action: 'check', drawer: checkMatch[1].toUpperCase() };
    }

    // LOW STOCK REPORT: "low stock report", "what's running low"
    if (/low stock|running low|what.*low|critical stock/.test(transcript)) {
      return { action: 'low_stock' };
    }

    // JOB STATUS: "job status", "pending jobs", "how many jobs"
    if (/job status|pending jobs|how many jobs|jobs? today/.test(transcript)) {
      return { action: 'job_status' };
    }

    return null;
  }

  async executeCommand(parsed) {
    this.updateUI('processing');
    this.showFeedback(`Executing: ${parsed.action}...`, 'processing');

    try {
      switch (parsed.action) {
        case 'help':
          this.showHelp();
          this.speak('Available commands: go to page name, check drawer location, receive or pull quantity from drawer, low stock report, job status.');
          break;

        case 'navigate':
          this.speak(`Navigating to ${parsed.label}.`);
          this.showFeedback(`Going to ${parsed.label}...`, 'success');
          setTimeout(() => window.location.href = parsed.url, 800);
          break;

        case 'receive':
          await this.adjustStock(parsed.drawer, parsed.quantity, 'receive');
          break;

        case 'pull':
          await this.adjustStock(parsed.drawer, -parsed.quantity, 'manual');
          break;

        case 'check':
          await this.checkDrawer(parsed.drawer);
          break;

        case 'low_stock':
          const resp = await fetch('/api/health');
          const data = await resp.json();
          const critical = data.lenses ? data.lenses.filter(l => l.urgency === 'critical' || l.urgency === 'out') : [];
          const msg = critical.length > 0
            ? `${critical.length} items are critical or out of stock.`
            : 'All stock levels look good.';
          this.speak(msg);
          this.showFeedback(msg, critical.length > 0 ? 'error' : 'success');
          break;

        case 'job_status':
          const jobResp = await fetch('/jobs', {headers: {'X-Requested-With': 'XMLHttpRequest'}});
          this.speak('Navigating to jobs queue.');
          this.showFeedback('Opening jobs queue...', 'success');
          setTimeout(() => window.location.href = '/jobs', 800);
          break;
      }
    } catch(err) {
      this.showFeedback('Error: ' + err.message, 'error');
      this.speak('There was an error executing that command.');
    }

    this.updateUI('idle');
  }

  async adjustStock(drawerLocation, delta, txType) {
    // First look up the lens by drawer location
    const resp = await fetch('/api/voice/execute', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command: 'lookup_drawer', params: { location: drawerLocation } })
    });
    const data = await resp.json();

    if (!data.success) {
      this.showFeedback(`No lens found in drawer ${drawerLocation}`, 'error');
      this.speak(`I couldn't find drawer ${drawerLocation}.`);
      return;
    }

    const lens = data.lens;
    const techName = document.getElementById('statusTechName')?.textContent || 'Voice';

    const adjustResp = await fetch('/api/stock/adjust', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        lens_id: lens.id,
        delta: delta,
        transaction_type: txType,
        note: 'Voice command',
        technician: techName
      })
    });
    const adjustData = await adjustResp.json();

    if (adjustData.success !== false) {
      const action = delta > 0 ? 'Added' : 'Removed';
      const qty = Math.abs(delta);
      const newQty = adjustData.new_quantity || (lens.quantity + delta);
      const msg = `${action} ${qty} units at drawer ${drawerLocation}. Now ${newQty} units.`;
      this.showFeedback(msg, 'success');
      this.speak(msg);
    } else {
      this.showFeedback(adjustData.error || 'Stock adjustment failed', 'error');
      this.speak('Stock adjustment failed.');
    }
  }

  async checkDrawer(drawerLocation) {
    const resp = await fetch('/api/voice/execute', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command: 'check_drawer', params: { location: drawerLocation } })
    });
    const data = await resp.json();

    if (data.success) {
      this.showFeedback(data.message, data.data.quantity > 5 ? 'success' : 'error');
      this.speak(data.message);
    } else {
      this.showFeedback(`Drawer ${drawerLocation} not found`, 'error');
      this.speak(data.message);
    }
  }

  speak(text) {
    if (!this.synthesis) return;
    this.synthesis.cancel();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 1.1;
    utterance.pitch = 1.0;
    utterance.volume = 0.8;
    // Try to use a good voice
    const voices = this.synthesis.getVoices();
    const preferred = voices.find(v => v.name.includes('Google') || v.name.includes('Microsoft') || v.name.includes('Samantha'));
    if (preferred) utterance.voice = preferred;
    this.synthesis.speak(utterance);
  }

  startListening() {
    if (!this.isSupported) {
      this.showFeedback('Voice commands not supported in this browser. Try Chrome.', 'error');
      return;
    }
    if (this.isListening) { this.stopListening(); return; }
    try {
      this.recognition.start();
    } catch(e) {
      // Already started
    }
  }

  stopListening() {
    if (this.recognition) this.recognition.stop();
    this.isListening = false;
    this.updateUI('idle');
  }

  toggle() {
    if (this.isListening) this.stopListening();
    else this.startListening();
  }

  updateUI(state) {
    const btn = document.getElementById('voiceBtn');
    const icon = document.getElementById('voiceBtnIcon');
    const pulse = document.getElementById('voicePulse');
    const waveform = document.getElementById('voiceWaveform');

    if (!btn) return;

    btn.className = `btn btn-sm position-relative voice-btn voice-btn-${state}`;

    if (state === 'listening') {
      icon.className = 'bi bi-mic-fill';
      if (pulse) pulse.classList.remove('d-none');
      if (waveform) waveform.classList.remove('d-none');
    } else if (state === 'processing') {
      icon.className = 'bi bi-cpu-fill';
      if (pulse) pulse.classList.remove('d-none');
      if (waveform) waveform.classList.add('d-none');
    } else {
      icon.className = 'bi bi-mic';
      if (pulse) pulse.classList.add('d-none');
      if (waveform) waveform.classList.add('d-none');
    }
  }

  showTranscript(text, type) {
    const el = document.getElementById('voiceTranscript');
    if (!el) return;
    el.textContent = text;
    el.className = `voice-transcript voice-transcript-${type}`;
    el.style.display = 'block';
    if (type === 'final') {
      setTimeout(() => { el.style.display = 'none'; }, 3000);
    }
  }

  showFeedback(message, type) {
    const container = document.getElementById('voiceFeedbackContainer');
    if (!container) return;

    const chip = document.createElement('div');
    chip.className = `voice-chip voice-chip-${type} animate-in-right`;
    chip.innerHTML = `
      <i class="bi ${type === 'success' ? 'bi-check-circle' : type === 'error' ? 'bi-x-circle' : type === 'processing' ? 'bi-cpu' : 'bi-mic'} me-1"></i>
      ${message}
    `;
    container.appendChild(chip);
    setTimeout(() => { chip.style.opacity = '0'; setTimeout(() => chip.remove(), 300); }, 4000);
  }

  showHelp() {
    const overlay = document.getElementById('voiceHelpOverlay');
    if (overlay) {
      overlay.classList.toggle('d-none');
    }
  }

  addToHistory(transcript, parsed) {
    this.history.unshift({ transcript, action: parsed.action, time: new Date().toISOString() });
    if (this.history.length > 10) this.history.pop();
    localStorage.setItem('voice_history', JSON.stringify(this.history));

    const histEl = document.getElementById('voiceHistoryList');
    if (histEl) {
      const item = document.createElement('div');
      item.className = 'voice-history-item';
      item.innerHTML = `<span class="text-muted-custom" style="font-size:0.7rem">${new Date().toLocaleTimeString()}</span> ${transcript}`;
      histEl.prepend(item);
    }
  }

  toggleHistory() {
    const panel = document.getElementById('voiceHistoryPanel');
    if (panel) panel.classList.toggle('d-none');
  }
}

// Initialize
window.voiceSystem = new VoiceCommandSystem();

// Keyboard shortcut: Alt+V
document.addEventListener('keydown', (e) => {
  if (e.altKey && e.key === 'v') {
    e.preventDefault();
    voiceSystem.toggle();
  }
  if (e.key === 'Escape' && voiceSystem.isListening) {
    voiceSystem.stopListening();
  }
});
