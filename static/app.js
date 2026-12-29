(() => {
  const startBtn = document.getElementById("startBtn");
  const muteBtn = document.getElementById("muteBtn");
  const stopBtn = document.getElementById("stopBtn");
  const statusDot = document.getElementById("statusDot");
  const statusText = document.getElementById("statusText");
  const transcriptEl = document.getElementById("transcript");
  const textForm = document.getElementById("textForm");
  const textInput = document.getElementById("textInput");
  const sendTextBtn = document.getElementById("sendTextBtn");
  const lookupForm = document.getElementById("lookupForm");
  const phoneLookupInput = document.getElementById("phoneLookupInput");

  const mVad = document.getElementById("mVad");
  const mStt = document.getElementById("mStt");
  const mLlm = document.getElementById("mLlm");
  const mTts = document.getElementById("mTts");
  const mE2e = document.getElementById("mE2e");

  let ws = null;
  let mediaStream = null;
  let audioCtx = null;
  let processorNode = null;
  let sourceNode = null;
  let isMicMuted = false;

  // TTS audio playback queue with instant barge-in cancellation
  let incomingChunks = [];
  let playbackQueue = Promise.resolve();
  let activeSources = new Set();
  let playbackEpoch = 0;
  let pendingPlayCount = 0;

  function setStatus(label, dotMode) {
    statusText.textContent = label;
    statusDot.className = "dot" + (dotMode ? " " + dotMode : "");
  }

  function applyVoiceState(state) {
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      setStatus("Idle", "");
      return;
    }
    switch (state) {
      case "listening":
        setStatus(isMicMuted ? "Muted" : "Listening...", isMicMuted ? "" : "listening");
        break;
      case "thinking":
        setStatus("Thinking...", "thinking");
        break;
      case "speaking":
        setStatus("Speaking...", "speaking");
        break;
      default:
        setStatus(isMicMuted ? "Muted" : "Connected", isMicMuted ? "" : "live");
        break;
    }
  }

  function addMessage(role, text) {
    const div = document.createElement("div");
    div.className = `msg ${role}`;
    div.textContent = text;
    transcriptEl.appendChild(div);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function sendTextMessage(text) {
    const cleaned = (text || "").trim();
    if (!cleaned) return;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "user_text", text: cleaned }));
    } else {
      textInput.value = cleaned;
      addMessage("system", "Click \"Start Call\" to send this request.");
    }
  }

  function renderWelcomeCatalog(catalog) {
    const wrapper = document.createElement("div");
    wrapper.className = "catalog-card";

    const greeting = document.createElement("div");
    greeting.className = "catalog-greeting";
    greeting.textContent = catalog.greeting || "Welcome to CarePlus Clinic!";
    wrapper.appendChild(greeting);

    const grid = document.createElement("div");
    grid.className = "catalog-grid";

    (catalog.services || []).forEach((svc) => {
      const card = document.createElement("div");
      card.className = "service-item";

      const top = document.createElement("div");
      top.className = "service-top";

      const nameEl = document.createElement("span");
      nameEl.className = "service-name";
      nameEl.textContent = svc.name;

      const priceEl = document.createElement("span");
      priceEl.className = "service-price";
      priceEl.textContent = svc.price_display;

      top.appendChild(nameEl);
      top.appendChild(priceEl);
      card.appendChild(top);

      const meta = document.createElement("div");
      meta.className = "service-meta";
      meta.textContent = `${svc.duration_minutes} min • ${svc.doctor}`;
      card.appendChild(meta);

      if (svc.languages) {
        const lang = document.createElement("div");
        lang.innerHTML = `<span class="lang-tag">Languages: ${escapeHtml(svc.languages)}</span>`;
        card.appendChild(lang);
      }

      const pills = document.createElement("div");
      pills.className = "slot-pills";
      (svc.free_slots || []).forEach((slot) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "slot-pill";
        btn.textContent = slot.label;
        btn.addEventListener("click", () => {
          sendTextMessage(
            `I would like to book ${svc.name} with ${svc.doctor} on ${slot.date} at ${slot.time_ist} (slot ${slot.slot_id}).`
          );
        });
        pills.appendChild(btn);
      });
      card.appendChild(pills);
      grid.appendChild(card);
    });

    wrapper.appendChild(grid);

    if (catalog.policy_note) {
      const policy = document.createElement("div");
      policy.className = "policy-note";
      policy.textContent = catalog.policy_note;
      wrapper.appendChild(policy);
    }

    transcriptEl.appendChild(wrapper);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function renderBookingConfirmedCard(booking) {
    const card = document.createElement("div");
    card.className = "booking-card";
    card.innerHTML = `
      <div class="booking-header">
        <span class="booking-badge">Booking Confirmed</span>
        <span class="booking-id">${escapeHtml(booking.booking_id || "")}</span>
      </div>
      <div class="booking-grid">
        <div class="booking-field"><span>Consultation</span>${escapeHtml(booking.consultation || "")}</div>
        <div class="booking-field"><span>Doctor</span>${escapeHtml(booking.doctor || "")}</div>
        <div class="booking-field"><span>Date &amp; Time</span>${escapeHtml(booking.date || "")} • ${escapeHtml(booking.time_ist || "")}</div>
        <div class="booking-field"><span>Fee</span>${escapeHtml(booking.price_display || "")}</div>
        <div class="booking-field"><span>Patient</span>${escapeHtml(booking.patient_name || "")} (${escapeHtml(booking.patient_phone || "")})</div>
        <div class="booking-field"><span>Location</span>${escapeHtml(booking.clinic_location || "CarePlus Clinic, Kollam, Kerala")}</div>
      </div>
    `;
    transcriptEl.appendChild(card);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function renderMyBookingsCard(data) {
    const card = document.createElement("div");
    card.className = "lookup-card";

    const header = document.createElement("div");
    header.className = "catalog-greeting";
    header.textContent =
      data.count > 0
        ? `Upcoming Confirmed Bookings for ${data.phone} (${data.count})`
        : `No upcoming confirmed bookings found for ${data.phone}.`;
    card.appendChild(header);

    (data.bookings || []).forEach((bk) => {
      const row = document.createElement("div");
      row.className = "lookup-item";

      const slot = bk.slot || {};
      const info = document.createElement("div");
      info.innerHTML = `
        <strong>${escapeHtml(bk.booking_id)}</strong> &mdash;
        ${escapeHtml(slot.service || "")} with ${escapeHtml(slot.doctor || "")}<br/>
        <span style="color:#94a3b8;">${escapeHtml(slot.date || "")} • ${escapeHtml(slot.time_ist || "")} • ${escapeHtml(slot.price_display || "")}</span>
      `;
      row.appendChild(info);

      const actions = document.createElement("div");
      actions.className = "lookup-actions";

      const reschedBtn = document.createElement("button");
      reschedBtn.type = "button";
      reschedBtn.className = "btn-mini";
      reschedBtn.textContent = "Reschedule";
      reschedBtn.addEventListener("click", () => {
        sendTextMessage(`I want to reschedule booking ${bk.booking_id}.`);
      });

      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn-mini danger";
      cancelBtn.textContent = "Cancel";
      cancelBtn.addEventListener("click", () => {
        sendTextMessage(`I want to cancel booking ${bk.booking_id}.`);
      });

      actions.appendChild(reschedBtn);
      actions.appendChild(cancelBtn);
      row.appendChild(actions);
      card.appendChild(row);
    });

    transcriptEl.appendChild(card);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function isAudioActive() {
    return activeSources.size > 0 || pendingPlayCount > 0 || incomingChunks.length > 0;
  }

  function stopAllAudio() {
    playbackEpoch += 1;
    incomingChunks = [];
    pendingPlayCount = 0;
    playbackQueue = Promise.resolve();
    for (const src of activeSources) {
      try {
        src.onended = null;
        src.stop();
      } catch (_) { }
    }
    activeSources.clear();
  }

  function enqueuePlayback(arrayBuffer) {
    if (!audioCtx || !arrayBuffer || arrayBuffer.byteLength === 0) return;
    const epoch = playbackEpoch;
    pendingPlayCount += 1;
    playbackQueue = playbackQueue.then(async () => {
      if (!audioCtx || epoch !== playbackEpoch) {
        if (epoch === playbackEpoch) pendingPlayCount = Math.max(0, pendingPlayCount - 1);
        return;
      }
      try {
        const decoded = await audioCtx.decodeAudioData(arrayBuffer.slice(0));
        if (!audioCtx || epoch !== playbackEpoch) return;
        await new Promise((resolve) => {
          const src = audioCtx.createBufferSource();
          src.buffer = decoded;
          src.connect(audioCtx.destination);
          activeSources.add(src);
          src.onended = () => {
            activeSources.delete(src);
            resolve();
          };
          src.start();
        });
      } catch (err) {
        if (epoch === playbackEpoch) {
          console.warn("Audio decode error:", err);
        }
      } finally {
        if (epoch === playbackEpoch) {
          pendingPlayCount = Math.max(0, pendingPlayCount - 1);
        }
      }
    });
  }

  function downsampleTo16kInt16(float32Samples, inputSampleRate) {
    const targetRate = 16000;
    if (inputSampleRate === targetRate) {
      const out = new Int16Array(float32Samples.length);
      for (let i = 0; i < float32Samples.length; i++) {
        const s = Math.max(-1, Math.min(1, float32Samples[i]));
        out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      return out.buffer;
    }
    const ratio = inputSampleRate / targetRate;
    const newLength = Math.round(float32Samples.length / ratio);
    const out = new Int16Array(newLength);
    let offsetResult = 0;
    let offsetBuffer = 0;
    while (offsetResult < out.length) {
      const nextOffsetBuffer = Math.round((offsetResult + 1) * ratio);
      let accum = 0;
      let count = 0;
      for (let i = offsetBuffer; i < nextOffsetBuffer && i < float32Samples.length; i++) {
        accum += float32Samples[i];
        count++;
      }
      const avg = count > 0 ? accum / count : 0;
      const clamped = Math.max(-1, Math.min(1, avg));
      out[offsetResult] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
      offsetResult++;
      offsetBuffer = nextOffsetBuffer;
    }
    return out.buffer;
  }

  function updateMetrics(m) {
    const fmt = (v) => (v === null || v === undefined ? "-- ms" : `${Math.round(v)} ms`);
    mVad.textContent = fmt(m.vad_ms);
    mStt.textContent = fmt(m.stt_ms);
    mLlm.textContent = fmt(m.llm_ttft_ms);
    mTts.textContent = fmt(m.tts_ttfa_ms);
    mE2e.textContent = fmt(m.total_e2e_ms);
  }

  async function startCall() {
    startBtn.disabled = true;
    isMicMuted = false;
    muteBtn.classList.remove("muted");
    muteBtn.textContent = "Mute Mic";
    setStatus("Connecting...", "");

    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
    } catch (err) {
      addMessage("system", `Microphone unavailable (${err.message}). Using text mode.`);
      mediaStream = null;
    }

    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    ws = new WebSocket(`${proto}//${location.host}/ws/call`);
    ws.binaryType = "arraybuffer";

    ws.onopen = () => {
      stopBtn.disabled = false;
      muteBtn.disabled = !mediaStream;
      textInput.disabled = false;
      sendTextBtn.disabled = false;
      setStatus("Connected", "live");

      if (mediaStream && audioCtx) {
        sourceNode = audioCtx.createMediaStreamSource(mediaStream);
        processorNode = audioCtx.createScriptProcessor(2048, 1, 1);
        processorNode.onaudioprocess = (event) => {
          if (!ws || ws.readyState !== WebSocket.OPEN || isMicMuted) return;
          const input = event.inputBuffer.getChannelData(0);
          const pcm16 = downsampleTo16kInt16(input, audioCtx.sampleRate);
          ws.send(pcm16);
        };
        sourceNode.connect(processorNode);
        const silentGain = audioCtx.createGain();
        silentGain.gain.value = 0;
        processorNode.connect(silentGain);
        silentGain.connect(audioCtx.destination);
      }
    };

    ws.onmessage = async (event) => {
      if (event.data instanceof ArrayBuffer) {
        incomingChunks.push(new Uint8Array(event.data));
        return;
      }

      const msg = JSON.parse(event.data);
      switch (msg.type) {
        case "welcome_catalog":
          renderWelcomeCatalog(msg);
          break;
        case "voice_state":
          applyVoiceState(msg.state);
          break;
        case "vad_state":
          if (msg.speaking) {
            applyVoiceState("listening");
          }
          break;
        case "stop_audio": {
          const wasPlaying = isAudioActive();
          stopAllAudio();
          if (wasPlaying) {
            addMessage("system", "[Barge-in: stopped assistant audio]");
          }
          break;
        }
        case "audio_start":
          incomingChunks = [];
          break;
        case "audio_end":
          if (!msg.cancelled && incomingChunks.length > 0) {
            const totalLen = incomingChunks.reduce((acc, c) => acc + c.byteLength, 0);
            const merged = new Uint8Array(totalLen);
            let offset = 0;
            for (const c of incomingChunks) {
              merged.set(c, offset);
              offset += c.byteLength;
            }
            incomingChunks = [];
            enqueuePlayback(merged.buffer);
          } else {
            incomingChunks = [];
          }
          break;
        case "booking_confirmed":
          if (msg.booking) {
            renderBookingConfirmedCard(msg.booking);
          }
          break;
        case "transcript":
          addMessage(msg.role, msg.text);
          break;
        case "metrics":
          updateMetrics(msg);
          break;
        case "error":
          addMessage("system", msg.message);
          break;
      }
    };

    ws.onclose = () => cleanup();
    ws.onerror = () => {
      addMessage("system", "WebSocket connection error.");
      cleanup();
    };
  }

  function cleanup() {
    stopAllAudio();
    if (processorNode) {
      processorNode.disconnect();
      processorNode = null;
    }
    if (sourceNode) {
      sourceNode.disconnect();
      sourceNode = null;
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
    }
    if (audioCtx) {
      audioCtx.close().catch(() => { });
      audioCtx = null;
    }
    isMicMuted = false;
    muteBtn.disabled = true;
    muteBtn.classList.remove("muted");
    muteBtn.textContent = "Mute Mic";
    startBtn.disabled = false;
    stopBtn.disabled = true;
    textInput.disabled = true;
    sendTextBtn.disabled = true;
    setStatus("Idle", "");
  }

  function endCall() {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: "end_call" }));
      ws.close();
    }
    cleanup();
  }

  muteBtn.addEventListener("click", () => {
    isMicMuted = !isMicMuted;
    if (mediaStream) {
      mediaStream.getAudioTracks().forEach((t) => {
        t.enabled = !isMicMuted;
      });
    }
    muteBtn.classList.toggle("muted", isMicMuted);
    muteBtn.textContent = isMicMuted ? "Unmute Mic" : "Mute Mic";
    setStatus(isMicMuted ? "Muted" : "Connected", isMicMuted ? "" : "live");
  });

  lookupForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const phone = phoneLookupInput.value.trim();
    if (!phone) {
      addMessage("system", "Enter a phone number (e.g. +91 98765 43210) to check bookings.");
      return;
    }
    try {
      const resp = await fetch(`/api/bookings?phone=${encodeURIComponent(phone)}`);
      const data = await resp.json();
      if (!resp.ok || data.ok === false) {
        addMessage("system", data.message || "Could not look up bookings for that phone number.");
        return;
      }
      renderMyBookingsCard(data);
    } catch (err) {
      addMessage("system", `Lookup failed: ${err.message}`);
    }
  });

  startBtn.addEventListener("click", startCall);
  stopBtn.addEventListener("click", endCall);
  textForm.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = textInput.value.trim();
    if (!val || !ws || ws.readyState !== WebSocket.OPEN) return;
    ws.send(JSON.stringify({ type: "user_text", text: val }));
    textInput.value = "";
  });
})();
