import { useEffect, useRef, useState } from "react";

/**
 * Microphone capture for the panel composers (S1).
 *
 * The negotiation, the recorder lifecycle and the microphone release are the same in
 * every composer, so they live here once instead of being pasted per surface. The hook
 * owns no transport: it hands the finished recording to `onRecorded` and the caller
 * decides where it goes.
 *
 * Formats Meta accepts come first so a browser that can produce one is left untouched by
 * the server. Chromium only offers webm, which Meta rejects: the api remuxes it to
 * ogg/opus before uploading, so the recording works everywhere instead of being disabled
 * outside Firefox/Safari.
 */
export const RECORDING_MIME_CANDIDATES = [
  "audio/ogg;codecs=opus",
  "audio/mp4",
  "audio/aac",
  "audio/webm;codecs=opus",
  "audio/webm",
] as const;

/** The first mime type this browser can record, or `null` when it can record none. */
export function supportedRecordingMime(): string | null {
  if (typeof MediaRecorder === "undefined") return null;
  return RECORDING_MIME_CANDIDATES.find((mime) => MediaRecorder.isTypeSupported(mime)) ?? null;
}

/** Container extension for the negotiated mime, used only to name the uploaded file. */
export function recordingExtension(mime: string): string {
  return ["audio/ogg", "audio/mp4", "audio/webm", "audio/aac"]
    .find((container) => mime.startsWith(container))?.split("/")[1] ?? "ogg";
}

export interface UseAudioRecorderOptions {
  /** Receives the finished recording. Never called for a cancelled one. */
  onRecorded: (file: File) => void;
  /** A microphone failure is reported here instead of being swallowed. */
  onError?: (message: string) => void;
}

export interface AudioRecorder {
  recording: boolean;
  /** Elapsed seconds, for the timer the operator watches. */
  seconds: number;
  /** Negotiated mime, `null` when this browser cannot record at all. */
  mime: string | null;
  start: () => Promise<void>;
  /** Finishes the recording and hands it to `onRecorded`. */
  stop: () => void;
  /** Discards the recording: no callback, no request. */
  cancel: () => void;
}

export function useAudioRecorder({ onRecorded, onError }: UseAudioRecorderOptions): AudioRecorder {
  const [recording, setRecording] = useState(false);
  const [seconds, setSeconds] = useState(0);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const cancelledRef = useRef(false);
  // One request at a time: a second click while `getUserMedia` is pending would open a
  // second stream and leak the first one's microphone.
  const pendingRef = useRef(false);
  // The callbacks are read from the recorder's own event handlers, which outlive the
  // render that created them.
  const callbacksRef = useRef({ onRecorded, onError });
  callbacksRef.current = { onRecorded, onError };
  // Evaluated on every render, like the composer that owned this logic before: the
  // negotiation is cheap and a browser never changes its answer mid-session.
  const mime = supportedRecordingMime();

  const releaseStream = () => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
  };

  const stopRecorder = () => {
    const recorder = recorderRef.current;
    // `stop()` throws on an inactive recorder, and unmount plus cancel can both land here.
    if (recorder && recorder.state !== "inactive") recorder.stop();
  };

  // Every exit releases the microphone: unmount included.
  useEffect(() => () => {
    cancelledRef.current = true;
    stopRecorder();
    releaseStream();
  }, []);

  useEffect(() => {
    if (!recording) return;
    const timer = window.setInterval(() => setSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [recording]);

  const start = async () => {
    if (!mime || recorderRef.current || pendingRef.current) return;
    pendingRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      cancelledRef.current = false;
      const recorder = new MediaRecorder(stream, { mimeType: mime });
      recorderRef.current = recorder;
      recorder.ondataavailable = (event) => { if (event.data.size) chunksRef.current.push(event.data); };
      recorder.onstop = () => {
        releaseStream();
        recorderRef.current = null;
        setRecording(false);
        // The blob is consumed here and dropped: nothing is kept client-side, and a
        // cancelled recording never becomes a request.
        const chunks = chunksRef.current;
        chunksRef.current = [];
        if (cancelledRef.current || chunks.length === 0) return;
        const blob = new Blob(chunks, { type: mime });
        callbacksRef.current.onRecorded(
          new File([blob], `dictado-${Date.now()}.${recordingExtension(mime)}`, { type: mime }),
        );
      };
      recorder.start();
      setSeconds(0);
      setRecording(true);
    } catch (error) {
      releaseStream();
      recorderRef.current = null;
      setRecording(false);
      callbacksRef.current.onError?.(
        error instanceof Error && error.message ? error.message : "No se pudo acceder al micrófono",
      );
    } finally {
      pendingRef.current = false;
    }
  };

  const stop = () => {
    cancelledRef.current = false;
    stopRecorder();
  };

  const cancel = () => {
    cancelledRef.current = true;
    stopRecorder();
    releaseStream();
    setRecording(false);
  };

  return { recording, seconds, mime, start, stop, cancel };
}
