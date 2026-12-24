import { INGEST_LIMITS } from '@/lib/constants';

export const COMPOSER_COMMAND_HELP =
  'Available command: /upload [text or URL] — upload notes, URLs, documents, or supported code/text files.';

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

function getBaseFilename(filename: string): string {
  const trimmed = filename.trim();
  const parts = trimmed.split(/[\\/]/);
  return parts[parts.length - 1] ?? trimmed;
}

export function getFileExtension(filename: string): string {
  const base = getBaseFilename(filename);
  const lastDot = base.lastIndexOf('.');
  if (lastDot <= 0) return '';
  return base.slice(lastDot).toLowerCase();
}

export function isAcceptedIngestFile(file: File): boolean {
  const base = getBaseFilename(file.name);
  if (!base) return false;
  const lowerBase = base.toLowerCase();
  if (
    (INGEST_LIMITS.ACCEPTED_FILENAMES as readonly string[]).some(
      (name) => name.toLowerCase() === lowerBase,
    )
  ) {
    return true;
  }
  const ext = getFileExtension(base);
  if (!ext) return false;
  return (INGEST_LIMITS.ACCEPTED_EXTENSIONS as readonly string[]).includes(ext);
}

export interface FileValidationResult {
  accepted: File[];
  error: string | null;
}

export type RejectedFileCode =
  'UNSUPPORTED_TYPE' | 'FILE_TOO_LARGE' | 'MAX_FILES_EXCEEDED' | 'TOTAL_SIZE_EXCEEDED';

export interface RejectedIngestFile {
  file: File;
  code: RejectedFileCode;
  reason: string;
}

export interface PartialFileValidationResult {
  accepted: File[];
  rejected: RejectedIngestFile[];
}

/**
 * Validates incoming files individually so valid files in a batch can proceed
 * while invalid files are returned with machine-readable codes and reasons.
 */
export function validateIngestFilesPartial(
  incomingFiles: File[],
  existingFiles: File[] = [],
): PartialFileValidationResult {
  const accepted: File[] = [...existingFiles];
  const rejected: RejectedIngestFile[] = [];

  if (incomingFiles.length === 0) {
    return { accepted, rejected };
  }

  let totalBytes = accepted.reduce((sum, file) => sum + file.size, 0);

  for (const file of incomingFiles) {
    if (!isAcceptedIngestFile(file)) {
      rejected.push({
        file,
        code: 'UNSUPPORTED_TYPE',
        reason: `Unsupported file "${file.name}". Supported formats: PDF, DOCX, Markdown, TXT, code/config/text files, Dockerfile, and Makefile.`,
      });
      continue;
    }

    if (file.size > INGEST_LIMITS.MAX_FILE_BYTES) {
      rejected.push({
        file,
        code: 'FILE_TOO_LARGE',
        reason: `"${file.name}" exceeds the 10 MiB per-file limit.`,
      });
      continue;
    }

    const alreadyAdded = accepted.some(
      (f) => f.name === file.name && f.size === file.size && f.lastModified === file.lastModified,
    );
    if (alreadyAdded) {
      continue;
    }

    if (accepted.length >= INGEST_LIMITS.MAX_FILES) {
      rejected.push({
        file,
        code: 'MAX_FILES_EXCEEDED',
        reason: `Skipped "${file.name}": you can attach at most ${INGEST_LIMITS.MAX_FILES} files per upload.`,
      });
      continue;
    }

    if (totalBytes + file.size > INGEST_LIMITS.MAX_TOTAL_BYTES) {
      rejected.push({
        file,
        code: 'TOTAL_SIZE_EXCEEDED',
        reason: `Skipped "${file.name}": combined file size exceeds the 25 MiB total upload limit.`,
      });
      continue;
    }

    accepted.push(file);
    totalBytes += file.size;
  }

  return { accepted, rejected };
}

/**
 * Validates incoming files against supported extensions/filenames, max file count (5),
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
        error: `Unsupported file "${file.name}". Supported formats: PDF, DOCX, Markdown, TXT, code/config/text files, Dockerfile, and Makefile.`,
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
