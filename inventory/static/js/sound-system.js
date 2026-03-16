/**
 * OptiLab Sound Design System
 * All sounds generated via Web Audio API - zero audio files needed
 */

class OptilabSoundSystem {
  constructor() {
    this.ctx = null;
    this.masterGain = null;
    this.enabled = localStorage.getItem('ol_sound_enabled') !== 'false';
    this.volume = parseFloat(localStorage.getItem('ol_sound_volume') || '0.4');
    this._initUI();
  }

  _initCtx() {
    if (!this.ctx) {
      try {
        this.ctx = new (window.AudioContext || window.webkitAudioContext)();
        this.masterGain = this.ctx.createGain();
        this.masterGain.gain.value = this.volume;
        this.masterGain.connect(this.ctx.destination);
      } catch(e) {
        this.enabled = false;
        console.warn('Web Audio not available:', e);
      }
    }
    if (this.ctx && this.ctx.state === 'suspended') {
      this.ctx.resume();
    }
  }

  _playTone(freq, duration, type = 'sine', peak = 0.3, startDelay = 0) {
    if (!this.enabled || !this.ctx) return;
    try {
      const osc = this.ctx.createOscillator();
      const gain = this.ctx.createGain();
      const t = this.ctx.currentTime + startDelay;

      osc.type = type;
      osc.frequency.setValueAtTime(freq, t);

      // ADSR envelope
      const attack = 0.005, decay = 0.05, sustain = peak * 0.7, release = duration * 0.4;
      gain.gain.setValueAtTime(0, t);
      gain.gain.linearRampToValueAtTime(peak, t + attack);
      gain.gain.linearRampToValueAtTime(sustain, t + attack + decay);
      gain.gain.setValueAtTime(sustain, t + duration - release);
      gain.gain.linearRampToValueAtTime(0, t + duration);

      osc.connect(gain);
      gain.connect(this.masterGain);
      osc.start(t);
      osc.stop(t + duration + 0.01);
    } catch(e) {}
  }

  _playNoise(duration, peak = 0.2, startDelay = 0) {
    if (!this.enabled || !this.ctx) return;
    try {
      const bufferSize = Math.floor(this.ctx.sampleRate * duration);
      const buffer = this.ctx.createBuffer(1, bufferSize, this.ctx.sampleRate);
      const data = buffer.getChannelData(0);
      for (let i = 0; i < bufferSize; i++) data[i] = (Math.random() * 2 - 1);

      const src = this.ctx.createBufferSource();
      src.buffer = buffer;

      const gain = this.ctx.createGain();
      const t = this.ctx.currentTime + startDelay;
      gain.gain.setValueAtTime(peak, t);
      gain.gain.exponentialRampToValueAtTime(0.001, t + duration);

      src.connect(gain);
      gain.connect(this.masterGain);
      src.start(t);
      src.stop(t + duration + 0.01);
    } catch(e) {}
  }

  // ========== SOUND EFFECTS ==========

  stockReceive() {
    this._initCtx();
    // Ascending cash register bell
    this._playTone(523, 0.12, 'sine', 0.35, 0);
    this._playTone(659, 0.12, 'sine', 0.35, 0.1);
    this._playTone(784, 0.18, 'sine', 0.4, 0.2);
    this._playTone(1047, 0.25, 'sine', 0.3, 0.3);
  }

  stockAdjustUp() {
    this._initCtx();
    this._playTone(880, 0.08, 'sine', 0.25, 0);
    this._playTone(1109, 0.1, 'sine', 0.2, 0.06);
  }

  stockAdjustDown() {
    this._initCtx();
    this._playTone(440, 0.08, 'sine', 0.2, 0);
    this._playTone(330, 0.1, 'sine', 0.18, 0.07);
  }

  wasteLogged() {
    this._initCtx();
    // Glass crack noise burst + descending tone
    this._playNoise(0.15, 0.3, 0);
    this._playTone(330, 0.2, 'sawtooth', 0.2, 0.1);
    this._playTone(220, 0.3, 'sawtooth', 0.15, 0.25);
  }

  jobComplete() {
    this._initCtx();
    // Victory fanfare: C-E-G-C
    const melody = [261, 329, 392, 523];
    melody.forEach((freq, i) => {
      this._playTone(freq, 0.15, 'sine', 0.35, i * 0.1);
    });
    // Final sustain
    this._playTone(523, 0.4, 'sine', 0.3, melody.length * 0.1);
  }

  jobPull() {
    this._initCtx();
    // Mechanical click
    this._playNoise(0.03, 0.4, 0);
    this._playTone(200, 0.08, 'square', 0.15, 0.03);
  }

  levelUp() {
    this._initCtx();
    // Triumphant 7-note ascending scale
    const notes = [261, 294, 329, 349, 392, 440, 494, 523];
    notes.forEach((freq, i) => {
      this._playTone(freq, 0.12, 'sine', 0.35, i * 0.07);
    });
    // Final triumphant chord
    const chordStart = notes.length * 0.07 + 0.05;
    [523, 659, 784].forEach(f => this._playTone(f, 0.6, 'sine', 0.25, chordStart));
  }

  achievementUnlock() {
    this._initCtx();
    // Magical sparkle arpeggio
    const arp = [523, 587, 659, 698, 784, 880, 988, 1047, 1175];
    arp.forEach((freq, i) => {
      this._playTone(freq, 0.1, 'triangle', 0.3, i * 0.045);
    });
    // Sparkle noise
    this._playNoise(0.05, 0.15, 0.1);
    this._playNoise(0.05, 0.15, 0.25);
    // Final chord
    const end = arp.length * 0.045 + 0.05;
    [523, 659, 784, 1047].forEach(f => this._playTone(f, 0.7, 'sine', 0.2, end));
  }

  lowStockAlert() {
    this._initCtx();
    // Two-tone alarm
    for (let i = 0; i < 3; i++) {
      this._playTone(880, 0.1, 'square', 0.2, i * 0.25);
      this._playTone(660, 0.1, 'square', 0.2, i * 0.25 + 0.12);
    }
  }

  outOfStock() {
    this._initCtx();
    // Descending error
    this._playTone(440, 0.15, 'sawtooth', 0.25, 0);
    this._playTone(330, 0.15, 'sawtooth', 0.2, 0.15);
    this._playTone(220, 0.3, 'sawtooth', 0.15, 0.3);
  }

  orderPlaced() {
    this._initCtx();
    // Confirmation: two-tone chime
    this._playTone(659, 0.15, 'sine', 0.3, 0);
    this._playTone(784, 0.25, 'sine', 0.3, 0.15);
  }

  error() {
    this._initCtx();
    this._playTone(180, 0.2, 'square', 0.3, 0);
  }

  navigate() {
    this._initCtx();
    this._playNoise(0.04, 0.08, 0);
    this._playTone(800, 0.06, 'sine', 0.1, 0);
  }

  buttonClick() {
    this._initCtx();
    this._playTone(1000, 0.04, 'square', 0.08, 0);
  }

  notificationReceive() {
    this._initCtx();
    this._playTone(587, 0.12, 'sine', 0.2, 0);
    this._playTone(784, 0.2, 'sine', 0.15, 0.1);
  }

  shiftStart() {
    this._initCtx();
    // Boot sequence
    const bootNotes = [220, 330, 440, 550, 660];
    bootNotes.forEach((freq, i) => {
      this._playTone(freq, 0.1, 'square', 0.15, i * 0.08);
    });
    this._playTone(880, 0.3, 'sine', 0.2, bootNotes.length * 0.08);
  }

  confetti() {
    this._initCtx();
    // Celebration: rapid ascending major scale + chord
    const scale = [261, 293, 329, 349, 392, 440, 494, 523, 587, 659];
    scale.forEach((freq, i) => {
      this._playTone(freq, 0.1, 'triangle', 0.25, i * 0.04);
    });
    // Big chord at end
    const end = scale.length * 0.04 + 0.05;
    [523, 659, 784, 1047].forEach(f => this._playTone(f, 0.6, 'sine', 0.2, end));
    this._playNoise(0.1, 0.1, 0);
  }

  exportComplete() {
    this._initCtx();
    this._playTone(523, 0.1, 'sine', 0.25, 0);
    this._playTone(659, 0.1, 'sine', 0.25, 0.08);
    this._playTone(784, 0.25, 'sine', 0.3, 0.16);
  }

  deleteAction() {
    this._initCtx();
    this._playTone(440, 0.1, 'sine', 0.2, 0);
    this._playTone(330, 0.15, 'sine', 0.15, 0.1);
  }

  toggleOn() {
    this._initCtx();
    this._playTone(660, 0.08, 'sine', 0.2, 0);
    this._playTone(880, 0.1, 'sine', 0.15, 0.06);
  }

  toggleOff() {
    this._initCtx();
    this._playTone(880, 0.08, 'sine', 0.2, 0);
    this._playTone(660, 0.1, 'sine', 0.15, 0.06);
  }

  voiceListening() {
    this._initCtx();
    this._playTone(440, 0.06, 'sine', 0.15, 0);
    this._playTone(550, 0.06, 'sine', 0.15, 0.05);
    this._playTone(660, 0.1, 'sine', 0.2, 0.1);
  }

  voiceSuccess() {
    this._initCtx();
    this._playTone(523, 0.08, 'sine', 0.2, 0);
    this._playTone(784, 0.15, 'sine', 0.2, 0.08);
  }

  voiceError() {
    this._initCtx();
    this._playTone(330, 0.12, 'sine', 0.2, 0);
    this._playTone(220, 0.2, 'sine', 0.15, 0.12);
  }

  searchResult() {
    this._initCtx();
    this._playTone(660, 0.08, 'triangle', 0.15, 0);
  }

  // ========== CONTROLS ==========

  toggle() {
    this._initCtx();
    this.enabled = !this.enabled;
    localStorage.setItem('ol_sound_enabled', this.enabled.toString());
    const icon = document.getElementById('soundToggleIcon');
    if (icon) icon.className = this.enabled ? 'bi bi-volume-up-fill' : 'bi bi-volume-mute-fill';
    const btn = document.getElementById('soundToggleBtn');
    if (btn) btn.title = this.enabled ? 'Sound ON (S to toggle)' : 'Sound OFF (S to toggle)';
    if (this.enabled) this.toggleOn();
    else this.toggleOff();
  }

  setVolume(val) {
    this.volume = parseFloat(val);
    localStorage.setItem('ol_sound_volume', val.toString());
    if (this.masterGain) this.masterGain.gain.value = this.volume;
  }

  _initUI() {
    document.addEventListener('DOMContentLoaded', () => {
      // Update UI state
      const icon = document.getElementById('soundToggleIcon');
      if (icon) icon.className = this.enabled ? 'bi bi-volume-up-fill' : 'bi bi-volume-mute-fill';

      const vol = document.getElementById('soundVolumeSlider');
      if (vol) vol.value = this.volume;

      // Hook into SocketIO events if available
      const hookSocket = () => {
        if (window.socket) {
          socket.on('live_event', (data) => {
            if (!this.enabled) return;
            if (data.event_type === 'receive') this.stockReceive();
            else if (data.event_type === 'waste') this.wasteLogged();
            else if (data.event_type === 'job_complete') this.jobComplete();
            else if (data.event_type === 'low_stock') this.lowStockAlert();
            else if (data.event_type === 'out_of_stock') this.outOfStock();
            else if (data.event_type === 'job_pull') this.jobPull();
          });
        } else {
          setTimeout(hookSocket, 500);
        }
      };
      setTimeout(hookSocket, 1000);

      // Hook into confetti
      const originalConfetti = window.launchConfetti;
      if (typeof originalConfetti === 'function') {
        window.launchConfetti = (...args) => {
          originalConfetti(...args);
          this.confetti();
        };
      }

      // Document events for custom sounds
      document.addEventListener('level-up', () => this.levelUp());
      document.addEventListener('achievement-unlock', () => this.achievementUnlock());
      document.addEventListener('notification-received', () => this.notificationReceive());

      // Keyboard shortcut: S
      document.addEventListener('keydown', (e) => {
        if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;
        if (e.key === 's' && !e.ctrlKey && !e.metaKey && !e.altKey) {
          this.toggle();
        }
      });
    });
  }
}

window.soundSystem = new OptilabSoundSystem();
