/* Voice helpers (STT via /api/stt, TTS via /api/tts) — shared by the
   customer/staff "new case" chat and the case-detail reply box.
   Both endpoints run fully local models (faster-whisper / Piper), so
   this is just plain fetch() calls, no external SDK. */
(function () {
  window.CQRVoice = {};

  // --- Speech-to-text: record from the mic, upload, insert transcript ---
  // One mic button can drive one target textarea. Click starts recording
  // (button pulses red + a live waveform bar appears next to it), click
  // again (or 30s auto-stop) sends the clip to /api/stt and inserts the
  // transcribed text into the textarea at the cursor.
  window.CQRVoice.attachMic = function (micBtn, textarea, onTranscribed) {
    if (!micBtn || !textarea) return;
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      micBtn.style.display = "none"; // no mic support in this browser — hide rather than show a dead button
      return;
    }

    let mediaRecorder = null;
    let chunks = [];
    let stream = null;
    let autoStopTimer = null;
    let recording = false;

    function setRecordingUI(on) {
      micBtn.classList.toggle("mic-recording", on);
      micBtn.title = on ? "Stop recording" : "Speak your message";
    }

    async function start() {
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } catch (e) {
        micBtn.title = "Microphone access denied";
        return;
      }
      chunks = [];
      const mimeType = MediaRecorder.isTypeSupported("audio/webm")
        ? "audio/webm"
        : "";
      mediaRecorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      mediaRecorder.ondataavailable = (e) => { if (e.data.size > 0) chunks.push(e.data); };
      mediaRecorder.onstop = onStop;
      mediaRecorder.start();
      recording = true;
      setRecordingUI(true);
      autoStopTimer = setTimeout(stop, 30000); // safety cap — a support message shouldn't need more than 30s
    }

    async function onStop() {
      clearTimeout(autoStopTimer);
      stream.getTracks().forEach((t) => t.stop());
      const blob = new Blob(chunks, { type: chunks[0] ? chunks[0].type : "audio/webm" });
      micBtn.classList.add("mic-busy");
      micBtn.disabled = true;
      try {
        const form = new FormData();
        form.append("audio", blob, "speech.webm");
        const res = await fetch("/api/stt", { method: "POST", body: form });
        const data = await res.json();
        if (!res.ok) throw new Error(data.error || "Transcription failed");
        if (data.text) {
          const sep = textarea.value && !textarea.value.endsWith(" ") ? " " : "";
          textarea.value = (textarea.value + sep + data.text).trim();
          textarea.dispatchEvent(new Event("input"));
          textarea.focus();
          if (onTranscribed) onTranscribed(data.text);
        }
      } catch (e) {
        console.error("STT error:", e);
      } finally {
        micBtn.classList.remove("mic-busy");
        micBtn.disabled = false;
      }
    }

    function stop() {
      if (mediaRecorder && recording) {
        recording = false;
        setRecordingUI(false);
        mediaRecorder.stop();
      }
    }

    micBtn.addEventListener("click", () => {
      if (recording) stop();
      else start();
    });
  };

  // --- Text-to-speech: fetch a WAV for a message and play it -----------
  // Returns the <button> markup for a per-message "read aloud" control;
  // callers insert this into a message bubble's HTML, then call
  // wireSpeakButtons() once the bubble is in the DOM.
  window.CQRVoice.speakButtonHtml = function () {
    return `<button type="button" class="speak-btn" title="Read aloud"><svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4V5Zm4 4a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12"/></svg></button>`;
  };

  let _currentAudio = null;

  window.CQRVoice.wireSpeakButtons = function (root) {
    (root || document).querySelectorAll(".speak-btn:not([data-wired])").forEach((btn) => {
      btn.setAttribute("data-wired", "1");
      btn.addEventListener("click", async () => {
        const bubble = btn.closest(".chat-message")?.querySelector(".chat-bubble");
        const text = bubble ? bubble.textContent.trim() : "";
        if (!text) return;

        if (_currentAudio) {
          _currentAudio.pause();
          _currentAudio = null;
        }

        btn.classList.add("speak-loading");
        try {
          const res = await fetch("/api/tts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text }),
          });
          if (!res.ok) {
            const data = await res.json().catch(() => ({}));
            throw new Error(data.error || "Text-to-speech failed");
          }
          const blob = await res.blob();
          const url = URL.createObjectURL(blob);
          const audio = new Audio(url);
          _currentAudio = audio;
          btn.classList.add("speak-playing");
          audio.addEventListener("ended", () => {
            btn.classList.remove("speak-playing");
            URL.revokeObjectURL(url);
          });
          audio.play();
        } catch (e) {
          console.error("TTS error:", e);
        } finally {
          btn.classList.remove("speak-loading");
        }
      });
    });
  };

  // --- Auto-read-aloud toggle (persisted for the session only) ---------
  window.CQRVoice.autoSpeakEnabled = function () {
    return sessionStorage.getItem("cqrAutoSpeak") === "1";
  };
  window.CQRVoice.setAutoSpeak = function (on) {
    sessionStorage.setItem("cqrAutoSpeak", on ? "1" : "0");
  };
})();
