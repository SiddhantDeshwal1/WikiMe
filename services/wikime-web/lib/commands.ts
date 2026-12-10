import { INGEST_LIMITS } from '@/lib/constants';

export const COMPOSER_COMMAND_HELP =
  'Available command: /upload [text or URL] — upload notes, URLs, or files (.txt, .md, .markdown, .pdf, .docx).';

export type ParsedComposerCommand =
  | {
      kind: 'upload';
      text: string;
    }
  | {
      kind: 'unknown_command';
      command: string;
      helpText: string;
    }
  | {
      kind: 'chat';
      text: string;
    };

/**
 * Parses leading slash commands from composer input.
 * - `/upload` (followed by whitespace or end-of-input) -> `{ kind: 'upload', text }`
 * - `/uploading` -> treated as ordinary chat text (`{ kind: 'chat', text }`), never `/upload`
 * - Any other leading `/<cmd>` -> `{ kind: 'unknown_command', command, helpText }`
 */
export function parseComposerCommand(input: string): ParsedComposerCommand {
  const trimmed = input.trim();
  if (!trimmed) {
    return { kind: 'chat', text: '' };
  }

  if (!trimmed.startsWith('/')) {
    return { kind: 'chat', text: trimmed };
  }

  // Only treat single-segment leading `/<cmd>` tokens as slash commands so paths like `/a/b` stay chat text.
  const match = trimmed.match(/^\/([a-zA-Z0-9_-]+)(?:\s+([\s\S]*))?$/);
  if (!match) {
    return { kind: 'chat', text: trimmed };
  }

  const rawCmd = match[1];
  const lowerCmd = rawCmd.toLowerCase();
  const remainder = (match[2] ?? '').trim();

  if (lowerCmd === 'upload') {
    return { kind: 'upload', text: remainder };
  }

  // Boundary guard: `/uploading` must behave as ordinary chat text rather than a command.
  if (lowerCmd === 'uploading') {
    return { kind: 'chat', text: trimmed };
  }

  return {
    kind: 'unknown_command',
    command: `/${rawCmd}`,
    helpText: COMPOSER_COMMAND_HELP,
  };
}

export function getFileExtension(filename: string): string {
  const lastDot = filename.lastIndexOf('.');
  if (lastDot < 0) return '';
  return filename.slice(lastDot).toLowerCase();
}

export function isAcceptedIngestFile(file: File): boolean {
  const ext = getFileExtension(file.name);
  return (INGEST_LIMITS.ACCEPTED_EXTENSIONS as readonly string[]).includes(ext);
}

export interface FileValidationResult {
  accepted: File[];
  error: string | null;
}

/**
 * Validates incoming files against supported extensions, max file count (5),
 * per-file limit (10 MiB), and combined upload limit (25 MiB).
 */
export function validateIngestFiles(
  incomingFiles: File[],
  existingFiles: File[] = [],
): FileValidationResult {
  if (incomingFiles.length === 0) {
    return { accepted: existingFiles, error: null };
  }

  const combined = [...existingFiles];

  for (const file of incomingFiles) {
    if (!isAcceptedIngestFile(file)) {
      return {
        accepted: existingFiles,
        error: `Unsupported file "${file.name}". Allowed formats: ${INGEST_LIMITS.ACCEPTED_EXTENSIONS.join(', ')}.`,
      };
    }

    if (file.size > INGEST_LIMITS.MAX_FILE_BYTES) {
      return {
        accepted: existingFiles,
        error: `"${file.name}" exceeds the 10 MiB per-file limit.`,
      };
    }

    const alreadyAdded = combined.some(
      (f) => f.name === file.name && f.size === file.size && f.lastModified === file.lastModified,
    );
    if (!alreadyAdded) {
      combined.push(file);
    }
  }

  if (combined.length > INGEST_LIMITS.MAX_FILES) {
    return {
      accepted: existingFiles,
      error: `You can attach at most ${INGEST_LIMITS.MAX_FILES} files per upload.`,
    };
  }

  const totalBytes = combined.reduce((sum, file) => sum + file.size, 0);
  if (totalBytes > INGEST_LIMITS.MAX_TOTAL_BYTES) {
    return {
      accepted: existingFiles,
      error: 'Combined file size exceeds the 25 MiB total upload limit.',
    };
  }

  return { accepted: combined, error: null };
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
