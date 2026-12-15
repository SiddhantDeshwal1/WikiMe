export function pickSupportedAudioMimeType(): string | undefined {
  if (typeof MediaRecorder === 'undefined') return undefined;
  if (typeof MediaRecorder.isTypeSupported !== 'function') return undefined;
  const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'];
  return candidates.find((type) => MediaRecorder.isTypeSupported(type));
}

export function formatMicrophoneError(err: unknown): string {
  const name =
    err && typeof err === 'object' && 'name' in err ? String((err as { name?: unknown }).name) : '';

  if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
    return 'Microphone permission denied. Please allow microphone access and try again.';
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return 'No microphone was found. Please connect a microphone and try again.';
  }
  if (name === 'NotReadableError' || name === 'TrackStartError') {
    return 'Microphone is busy or unavailable in another application.';
  }
  if (err instanceof Error && err.message.trim()) {
    return err.message;
  }
  return 'Unable to access microphone. Please check your browser settings.';
}

export function stopMediaRecorderToBlob(
  recorder: MediaRecorder,
  chunks: Blob[],
  fallbackMimeType = 'audio/webm',
): Promise<Blob | null> {
  const resolveBlob = (): Blob | null => {
    if (chunks.length === 0) return null;
    const type = recorder.mimeType || chunks[0]?.type || fallbackMimeType;
    return new Blob(chunks, { type });
  };

  if (recorder.state === 'inactive') {
    return Promise.resolve(resolveBlob());
  }

  return new Promise<Blob | null>((resolve) => {
    let settled = false;
    let safetyTimer = 0;

    const finish = () => {
      if (settled) return;
      settled = true;
      if (safetyTimer) {
        window.clearTimeout(safetyTimer);
      }
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      resolve(resolveBlob());
    };

    const existingOnData = recorder.ondataavailable;
    recorder.ondataavailable = (event: BlobEvent) => {
      existingOnData?.call(recorder, event);
    };
    recorder.onstop = finish;
    recorder.onerror = finish;
    safetyTimer = window.setTimeout(finish, 1500);

    try {
      recorder.stop();
    } catch {
      finish();
    }
  });
}
