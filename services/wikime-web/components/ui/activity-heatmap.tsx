'use client';

import React, { useCallback, useId, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { cn } from '@/lib/utils';
import { motionTokens } from './activity-heatmap-utils/motion-tokens';
import styles from './activity-heatmap-utils/activity-heatmap.module.css';

export type HeatmapLevel = 0 | 1 | 2 | 3 | 4;

export interface ActivityDay {
  date: string;
  count: number;
  level?: HeatmapLevel;
  prompt_tokens?: number;
  completion_tokens?: number;
  request_count?: number;
}

export type HeatmapUnit =
  | string
  | {
      one: string;
      other: string;
    };

export interface ActivityHeatmapProps {
  days: ActivityDay[];
  label?: string;
  period?: string;
  unit?: HeatmapUnit;
  thresholds?: readonly [number, number, number, number];
  weekStartsOn?: 0 | 1;
  selectedDate?: string | null;
  onSelectDate?: (date: string | null, day?: ActivityDay | null) => void;
  actions?: React.ReactNode;
  locale?: string;
  className?: string;
}

interface HeatmapCell {
  date: string;
  count: number;
  level: HeatmapLevel;
  col: number;
  row: number;
  wave: number;
  waveBack: number;
  day: ActivityDay;
}

interface MonthMarker {
  col: number;
  label: string;
}

interface WeekdayLabel {
  row: number;
  label: string;
  visible: boolean;
}

interface HeatmapModel {
  weeks: number;
  total: number;
  rows: HeatmapCell[][];
  cells: HeatmapCell[];
  byDate: Map<string, HeatmapCell>;
  months: MonthMarker[];
  weekdays: WeekdayLabel[];
}

const LEVELS: readonly HeatmapLevel[] = [0, 1, 2, 3, 4];
const MS_PER_DAY = 86_400_000;

function parseIsoDateUTC(value: string): Date | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value.trim());
  if (!match) return null;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const dt = new Date(Date.UTC(year, month - 1, day));
  if (dt.getUTCFullYear() !== year || dt.getUTCMonth() !== month - 1 || dt.getUTCDate() !== day) {
    return null;
  }
  return dt;
}

function formatIsoDateUTC(date: Date): string {
  const y = date.getUTCFullYear();
  const m = String(date.getUTCMonth() + 1).padStart(2, '0');
  const d = String(date.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

export function formatUnit(count: number, unit: HeatmapUnit): string {
  if (typeof unit === 'string') {
    return unit;
  }
  return Math.abs(count) === 1 ? unit.one : unit.other;
}

interface QuartileStats {
  q1: number;
  q2: number;
  q3: number;
  max: number;
  useQuartiles: boolean;
}

function computeQuartileStats(days: ActivityDay[]): QuartileStats {
  const positive = days
    .map((d) => d.count)
    .filter((c) => Number.isFinite(c) && c > 0)
    .sort((a, b) => a - b);

  if (positive.length === 0) {
    return { q1: 0, q2: 0, q3: 0, max: 0, useQuartiles: false };
  }

  const max = positive[positive.length - 1];
  const q1 = positive[Math.floor((positive.length - 1) * 0.25)];
  const q2 = positive[Math.floor((positive.length - 1) * 0.5)];
  const q3 = positive[Math.floor((positive.length - 1) * 0.75)];
  const useQuartiles = positive.length >= 4 && q1 < q2 && q2 < q3;

  return { q1, q2, q3, max, useQuartiles };
}

function resolveLevel(
  day: ActivityDay,
  thresholds: readonly [number, number, number, number] | undefined,
  quartiles: QuartileStats,
): HeatmapLevel {
  if (day.level === 0 || day.level === 1 || day.level === 2 || day.level === 3 || day.level === 4) {
    return day.level;
  }

  const count = Number.isFinite(day.count) ? day.count : 0;
  if (count <= 0) return 0;

  if (thresholds) {
    const [t1, t2, t3, t4] = thresholds;
    if (count >= t4) return 4;
    if (count >= t3) return 3;
    if (count >= t2) return 2;
    if (count >= t1) return 1;
    return 0;
  }

  if (quartiles.useQuartiles) {
    if (count <= quartiles.q1) return 1;
    if (count <= quartiles.q2) return 2;
    if (count <= quartiles.q3) return 3;
    return 4;
  }

  if (quartiles.max <= 0) return 0;
  const ratio = count / quartiles.max;
  if (ratio <= 0.25) return 1;
  if (ratio <= 0.5) return 2;
  if (ratio <= 0.75) return 3;
  return 4;
}

export function buildModel(
  days: ActivityDay[],
  options: {
    thresholds?: readonly [number, number, number, number];
    weekStartsOn?: 0 | 1;
    locale?: string;
  } = {},
): HeatmapModel {
  const weekStartsOn = options.weekStartsOn ?? 0;
  const locale = options.locale ?? 'en-US';
  const rows: HeatmapCell[][] = Array.from({ length: 7 }, () => []);
  const byDate = new Map<string, HeatmapCell>();

  const weekdayFormatter = new Intl.DateTimeFormat(locale, {
    weekday: 'short',
    timeZone: 'UTC',
  });
  // Anchor Sunday = 2024-01-07
  const anchorSundayMs = Date.UTC(2024, 0, 7);
  const weekdays: WeekdayLabel[] = Array.from({ length: 7 }, (_, row) => {
    const dow = (weekStartsOn + row) % 7;
    const dt = new Date(anchorSundayMs + dow * MS_PER_DAY);
    const visible =
      weekStartsOn === 0
        ? row === 1 || row === 3 || row === 5
        : row === 0 || row === 2 || row === 4;
    return {
      row,
      label: weekdayFormatter.format(dt),
      visible,
    };
  });

  const normalized = new Map<string, ActivityDay>();
  let minMs = Infinity;
  let maxMs = -Infinity;
  let total = 0;

  for (const item of days) {
    const dt = parseIsoDateUTC(item.date);
    if (!dt) continue;
    const iso = formatIsoDateUTC(dt);
    const safeCount = Number.isFinite(item.count) && item.count > 0 ? item.count : 0;
    const prev = normalized.get(iso);
    if (prev) {
      total -= prev.count;
    }
    const merged: ActivityDay = { ...item, date: iso, count: safeCount };
    normalized.set(iso, merged);
    total += safeCount;
    const ms = dt.getTime();
    if (ms < minMs) minMs = ms;
    if (ms > maxMs) maxMs = ms;
  }

  if (normalized.size === 0 || !Number.isFinite(minMs) || !Number.isFinite(maxMs)) {
    return {
      weeks: 0,
      total: 0,
      rows,
      cells: [],
      byDate,
      months: [],
      weekdays,
    };
  }

  const quartiles = computeQuartileStats(Array.from(normalized.values()));
  const minDate = new Date(minMs);
  const startOffset = (minDate.getUTCDay() - weekStartsOn + 7) % 7;
  const gridStartMs = minMs - startOffset * MS_PER_DAY;

  const maxDate = new Date(maxMs);
  const endOffset = (weekStartsOn + 6 - maxDate.getUTCDay() + 7) % 7;
  const gridEndMs = maxMs + endOffset * MS_PER_DAY;

  const totalDays = Math.round((gridEndMs - gridStartMs) / MS_PER_DAY) + 1;
  const weeks = Math.max(1, Math.ceil(totalDays / 7));

  const cells: HeatmapCell[] = [];
  const monthFormatter = new Intl.DateTimeFormat(locale, {
    month: 'short',
    timeZone: 'UTC',
  });
  const firstDatePerCol = new Map<number, Date>();

  for (let i = 0; i < totalDays; i += 1) {
    const ms = gridStartMs + i * MS_PER_DAY;
    if (ms < minMs || ms > maxMs) continue;

    const dt = new Date(ms);
    const iso = formatIsoDateUTC(dt);
    const col = Math.floor(i / 7);
    const row = i % 7;

    if (!firstDatePerCol.has(col)) {
      firstDatePerCol.set(col, dt);
    }

    const day = normalized.get(iso) ?? { date: iso, count: 0 };
    const level = resolveLevel(day, options.thresholds, quartiles);
    const wave = col + row * 0.45;
    const waveBack = Math.max(0, weeks - 1 - col) + (6 - row) * 0.45;

    const cell: HeatmapCell = {
      date: iso,
      count: day.count,
      level,
      col,
      row,
      wave,
      waveBack,
      day,
    };

    rows[row].push(cell);
    cells.push(cell);
    byDate.set(iso, cell);
  }

  const months: MonthMarker[] = [];
  let lastMonth = -1;
  let lastCol = -10;
  for (let col = 0; col < weeks; col += 1) {
    const dt = firstDatePerCol.get(col);
    if (!dt) continue;
    const month = dt.getUTCMonth();
    if (month !== lastMonth) {
      if (col - lastCol >= 2) {
        months.push({ col, label: monthFormatter.format(dt) });
        lastCol = col;
      }
      lastMonth = month;
    }
  }

  return {
    weeks,
    total,
    rows,
    cells,
    byDate,
    months,
    weekdays,
  };
}

export interface RollingNumberProps {
  value: number;
  locale?: string;
  className?: string;
}

const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)';

function subscribeReducedMotion(callback: () => void): () => void {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return () => {};
  }
  const mql = window.matchMedia(REDUCED_MOTION_QUERY);
  mql.addEventListener('change', callback);
  return () => mql.removeEventListener('change', callback);
}

function getReducedMotionSnapshot(): boolean {
  if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
    return false;
  }
  return window.matchMedia(REDUCED_MOTION_QUERY).matches;
}

function usePrefersReducedMotion(): boolean {
  const motionReduced = useReducedMotion();
  const mediaReduced = useSyncExternalStore(
    subscribeReducedMotion,
    getReducedMotionSnapshot,
    () => false,
  );
  return Boolean(motionReduced) || mediaReduced;
}

export function RollingNumber({ value, locale = 'en-US', className }: RollingNumberProps) {
  const reducedMotion = usePrefersReducedMotion();
  const formatted = useMemo(() => new Intl.NumberFormat(locale).format(value), [locale, value]);

  if (reducedMotion) {
    return <span className={cn(styles.rollingFrame, className)}>{formatted}</span>;
  }

  const chars = Array.from(formatted);

  return (
    <span className={cn(styles.rollingFrame, className)}>
      <span className={styles.srOnly}>{formatted}</span>
      <span className={styles.rolling} aria-hidden="true">
        {chars.map((char, index) => {
          const reverseSlot = chars.length - 1 - index;
          const isDigit = /\d/.test(char);
          if (!isDigit) {
            return (
              <span key={`sep-${reverseSlot}`} className={styles.placeChar}>
                {char}
              </span>
            );
          }

          return (
            <span key={`digit-${reverseSlot}`} className={styles.place}>
              <AnimatePresence mode="popLayout" initial={false}>
                <motion.span
                  key={char}
                  className={styles.placeChar}
                  initial={{ y: '65%', opacity: 0 }}
                  animate={{ y: '0%', opacity: 1 }}
                  exit={{ y: '-65%', opacity: 0 }}
                  transition={motionTokens.spring.snappy}
                >
                  {char}
                </motion.span>
              </AnimatePresence>
            </span>
          );
        })}
      </span>
    </span>
  );
}

export interface RiseTextProps {
  text: string;
  className?: string;
}

export function RiseText({ text, className }: RiseTextProps) {
  const reducedMotion = usePrefersReducedMotion();

  if (reducedMotion) {
    return <span className={cn(styles.rise, className)}>{text}</span>;
  }

  return (
    <span className={cn(styles.rise, className)}>
      <AnimatePresence mode="wait" initial={false}>
        <motion.span
          key={text}
          className={styles.riseLine}
          initial={{ y: 6, opacity: 0 }}
          animate={{ y: 0, opacity: 1 }}
          exit={{ y: -6, opacity: 0 }}
          transition={{ duration: motionTokens.duration.fast, ease: motionTokens.ease.enter }}
        >
          {text}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

interface HeatmapGridCellProps {
  cell: HeatmapCell;
  ariaLabel: string;
  isSelected: boolean;
  isTabStop: boolean;
  registerCellRef: (date: string, node: HTMLButtonElement | null) => void;
  onCellMouseEnter: (el: HTMLButtonElement, cell: HeatmapCell) => void;
  onCellFocus: (el: HTMLButtonElement, cell: HeatmapCell) => void;
  onCellToggle: (cell: HeatmapCell, isSelected: boolean) => void;
  onCellKeyDown: (e: React.KeyboardEvent<HTMLButtonElement>, cell: HeatmapCell) => void;
}

const HeatmapGridCell = React.memo(function HeatmapGridCell({
  cell,
  ariaLabel,
  isSelected,
  isTabStop,
  registerCellRef,
  onCellMouseEnter,
  onCellFocus,
  onCellToggle,
  onCellKeyDown,
}: HeatmapGridCellProps) {
  const cellStyle = useMemo(
    () =>
      ({
        '--col': cell.col,
        '--row': cell.row,
        '--wave': cell.wave,
        '--wave-back': cell.waveBack,
      }) as React.CSSProperties,
    [cell.col, cell.row, cell.wave, cell.waveBack],
  );

  return (
    <button
      ref={(node) => registerCellRef(cell.date, node)}
      type="button"
      role="gridcell"
      tabIndex={isTabStop ? 0 : -1}
      aria-label={ariaLabel}
      aria-selected={isSelected}
      data-date={cell.date}
      data-count={cell.count}
      data-level={cell.level}
      className={styles.cell}
      style={cellStyle}
      onMouseEnter={(e) => onCellMouseEnter(e.currentTarget, cell)}
      onFocus={(e) => onCellFocus(e.currentTarget, cell)}
      onClick={() => onCellToggle(cell, isSelected)}
      onKeyDown={(e) => onCellKeyDown(e, cell)}
    />
  );
});

export function ActivityHeatmap({
  days,
  label = 'Activity',
  period,
  unit = { one: 'contribution', other: 'contributions' },
  thresholds,
  weekStartsOn = 0,
  selectedDate: selectedDateProp,
  onSelectDate,
  actions,
  locale = 'en-US',
  className,
}: ActivityHeatmapProps) {
  const reducedMotion = usePrefersReducedMotion();
  const headingId = useId();
  const plotRef = useRef<HTMLDivElement>(null);
  const cellRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const [internalSelectedDate, setInternalSelectedDate] = useState<string | null>(null);
  const [focusedDate, setFocusedDate] = useState<string | null>(null);
  const [hoveredCell, setHoveredCell] = useState<HeatmapCell | null>(null);
  const [tipPos, setTipPos] = useState<{ left: number; top: number } | null>(null);
  const [previewLevel, setPreviewLevel] = useState<HeatmapLevel | null>(null);
  const [pinnedLevel, setPinnedLevel] = useState<HeatmapLevel | null>(null);

  const isControlled = selectedDateProp !== undefined;
  const activeSelectedDate = isControlled ? selectedDateProp : internalSelectedDate;
  const activeHighlight = pinnedLevel ?? previewLevel;

  const model = useMemo(
    () => buildModel(days, { thresholds, weekStartsOn, locale }),
    [days, thresholds, weekStartsOn, locale],
  );

  const numberFormatter = useMemo(() => new Intl.NumberFormat(locale), [locale]);
  const dateFormatter = useMemo(
    () =>
      new Intl.DateTimeFormat(locale, {
        weekday: 'short',
        month: 'short',
        day: 'numeric',
        year: 'numeric',
        timeZone: 'UTC',
      }),
    [locale],
  );

  const formatCellDate = useCallback(
    (iso: string) => {
      const dt = parseIsoDateUTC(iso);
      return dt ? dateFormatter.format(dt) : iso;
    },
    [dateFormatter],
  );

  const cellLabels = useMemo(() => {
    const formattedDates = new Map<string, string>();
    const ariaLabels = new Map<string, string>();
    for (const cell of model.cells) {
      const formattedDate = formatCellDate(cell.date);
      const cellUnit = formatUnit(cell.count, unit);
      formattedDates.set(cell.date, formattedDate);
      ariaLabels.set(
        cell.date,
        `${numberFormatter.format(cell.count)} ${cellUnit} on ${formattedDate}`,
      );
    }
    return { formattedDates, ariaLabels };
  }, [formatCellDate, model.cells, numberFormatter, unit]);

  const selectedCell = activeSelectedDate ? (model.byDate.get(activeSelectedDate) ?? null) : null;
  const tabStopDate =
    (focusedDate && model.byDate.has(focusedDate) ? focusedDate : null) ??
    (selectedCell ? selectedCell.date : null) ??
    model.cells[model.cells.length - 1]?.date ??
    null;

  const updateSelection = useCallback(
    (nextDate: string | null, day?: ActivityDay | null) => {
      if (!isControlled) {
        setInternalSelectedDate(nextDate);
      }
      onSelectDate?.(nextDate, day ?? null);
    },
    [isControlled, onSelectDate],
  );

  const showTipForElement = useCallback((el: HTMLElement | null, cell: HeatmapCell) => {
    setHoveredCell(cell);
    const plotRect = plotRef.current?.getBoundingClientRect();
    const cellRect = el?.getBoundingClientRect();

    if (plotRect && cellRect && plotRect.width > 0 && cellRect.width > 0) {
      const rawLeft = cellRect.left - plotRect.left + cellRect.width / 2;
      const clampedLeft = Math.max(48, Math.min(plotRect.width - 48, rawLeft));
      const top = cellRect.top - plotRect.top;
      setTipPos({ left: clampedLeft, top });
    } else {
      setTipPos({ left: cell.col * 15 + 6, top: cell.row * 15 });
    }
  }, []);

  const hideTip = useCallback(() => {
    setHoveredCell(null);
    setTipPos(null);
  }, []);

  const focusCell = useCallback(
    (target: HeatmapCell | undefined) => {
      if (!target) return;
      setFocusedDate(target.date);
      const btn = cellRefs.current.get(target.date) ?? null;
      btn?.focus();
      showTipForElement(btn, target);
    },
    [showTipForElement],
  );

  const handleCellKeyDown = useCallback(
    (event: React.KeyboardEvent<HTMLButtonElement>, cell: HeatmapCell) => {
      const { key, ctrlKey, metaKey } = event;
      const idx = model.cells.findIndex((c) => c.date === cell.date);

      switch (key) {
        case 'ArrowRight': {
          event.preventDefault();
          const sameRowNext = model.rows[cell.row].find((c) => c.col > cell.col);
          focusCell(sameRowNext ?? model.cells[Math.min(model.cells.length - 1, idx + 1)]);
          break;
        }
        case 'ArrowLeft': {
          event.preventDefault();
          const rowCells = model.rows[cell.row];
          const prevInRow = [...rowCells].reverse().find((c) => c.col < cell.col);
          focusCell(prevInRow ?? model.cells[Math.max(0, idx - 1)]);
          break;
        }
        case 'ArrowDown': {
          event.preventDefault();
          const next = model.cells[idx + 1];
          if (next) {
            focusCell(next);
          }
          break;
        }
        case 'ArrowUp': {
          event.preventDefault();
          const prev = model.cells[idx - 1];
          if (prev) {
            focusCell(prev);
          }
          break;
        }
        case 'Home': {
          event.preventDefault();
          if (ctrlKey || metaKey) {
            focusCell(model.cells[0]);
          } else {
            focusCell(model.rows[cell.row][0] ?? model.cells[0]);
          }
          break;
        }
        case 'End': {
          event.preventDefault();
          if (ctrlKey || metaKey) {
            focusCell(model.cells[model.cells.length - 1]);
          } else {
            const rowCells = model.rows[cell.row];
            focusCell(rowCells[rowCells.length - 1] ?? model.cells[model.cells.length - 1]);
          }
          break;
        }
        case 'Enter':
        case ' ': {
          event.preventDefault();
          if (activeSelectedDate === cell.date) {
            updateSelection(null, null);
          } else {
            updateSelection(cell.date, cell.day);
          }
          break;
        }
        case 'Escape': {
          event.preventDefault();
          hideTip();
          setPinnedLevel(null);
          if (activeSelectedDate) {
            updateSelection(null, null);
          }
          break;
        }
        default:
          break;
      }
    },
    [activeSelectedDate, focusCell, hideTip, model.cells, model.rows, updateSelection],
  );

  const registerCellRef = useCallback((date: string, node: HTMLButtonElement | null) => {
    if (node) {
      cellRefs.current.set(date, node);
    } else {
      cellRefs.current.delete(date);
    }
  }, []);

  const handleCellFocus = useCallback(
    (el: HTMLButtonElement, cell: HeatmapCell) => {
      setFocusedDate(cell.date);
      showTipForElement(el, cell);
    },
    [showTipForElement],
  );

  const handleCellToggle = useCallback(
    (cell: HeatmapCell, isSelected: boolean) => {
      if (isSelected) {
        updateSelection(null, null);
      } else {
        updateSelection(cell.date, cell.day);
      }
    },
    [updateSelection],
  );

  const unitText = formatUnit(model.total, unit);
  const totalSummarySr = `${numberFormatter.format(model.total)} ${unitText} — ${label}${period ? ` (${period})` : ''}`;

  return (
    <section
      className={cn(styles.root, 'font-sans', className)}
      aria-labelledby={headingId}
      onKeyDown={(e) => {
        if (e.key === 'Escape') {
          hideTip();
          setPinnedLevel(null);
        }
      }}
    >
      <div className={styles.header}>
        <div className={styles.summary}>
          <h2 id={headingId} className={styles.total}>
            <RollingNumber value={model.total} locale={locale} />
            <RiseText text={`${unitText} · ${label}`} />
          </h2>
          {period && <span className={styles.period}>{period}</span>}
          <span className={styles.srOnly} aria-live="polite">
            {totalSummarySr}
          </span>
        </div>
        {actions && <div className={styles.actions}>{actions}</div>}
      </div>

      {model.cells.length === 0 ? (
        <p className={styles.period}>No activity data available for this range.</p>
      ) : (
        <div className={styles.scroller}>
          <div className={styles.canvas} style={{ '--weeks': model.weeks } as React.CSSProperties}>
            <div className={styles.months} aria-hidden="true">
              {model.months.map((m) => (
                <span
                  key={`${m.col}-${m.label}`}
                  className={styles.month}
                  style={{ '--col': m.col } as React.CSSProperties}
                >
                  {m.label}
                </span>
              ))}
            </div>

            <div className={styles.weekdays} aria-hidden="true">
              {model.weekdays.map((wd) => (
                <span key={wd.row} className={styles.weekday}>
                  {wd.visible ? wd.label : ''}
                </span>
              ))}
            </div>

            <div
              ref={plotRef}
              className={styles.plot}
              onMouseLeave={hideTip}
              onBlur={(e) => {
                if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                  hideTip();
                }
              }}
            >
              <div
                role="grid"
                aria-label={`${label} calendar`}
                className={styles.grid}
                data-revealed={!reducedMotion ? 'true' : undefined}
                data-highlight={activeHighlight !== null ? String(activeHighlight) : undefined}
              >
                {model.rows.map((rowCells, rowIndex) => (
                  <div key={rowIndex} role="row" className={styles.row}>
                    {rowCells.map((cell) => (
                      <HeatmapGridCell
                        key={cell.date}
                        cell={cell}
                        ariaLabel={
                          cellLabels.ariaLabels.get(cell.date) ?? `${cell.count} on ${cell.date}`
                        }
                        isSelected={activeSelectedDate === cell.date}
                        isTabStop={tabStopDate === cell.date}
                        registerCellRef={registerCellRef}
                        onCellMouseEnter={showTipForElement}
                        onCellFocus={handleCellFocus}
                        onCellToggle={handleCellToggle}
                        onCellKeyDown={handleCellKeyDown}
                      />
                    ))}
                  </div>
                ))}
              </div>

              {selectedCell && (
                <motion.span
                  aria-hidden="true"
                  className={styles.ring}
                  style={
                    {
                      '--col': selectedCell.col,
                      '--row': selectedCell.row,
                    } as React.CSSProperties
                  }
                  initial={reducedMotion ? false : { opacity: 0, scale: 0.8 }}
                  animate={{ opacity: 1, scale: 1 }}
                  transition={motionTokens.spring.snappy}
                />
              )}

              <AnimatePresence>
                {hoveredCell && tipPos && (
                  <motion.div
                    role="tooltip"
                    className={styles.tip}
                    style={{ left: tipPos.left, top: tipPos.top }}
                    initial={reducedMotion ? { opacity: 1 } : { opacity: 0, y: 4, scale: 0.96 }}
                    animate={{ opacity: 1, y: 0, scale: 1 }}
                    exit={reducedMotion ? { opacity: 0 } : { opacity: 0, y: 2, scale: 0.96 }}
                    transition={reducedMotion ? { duration: 0 } : motionTokens.spring.snappy}
                  >
                    <div className={styles.bubble}>
                      <div className={styles.tipBody}>
                        <div className={styles.tipMeasure}>
                          <div className={styles.tipLines}>
                            <span className={styles.tipPrimary}>
                              {numberFormatter.format(hoveredCell.count)}{' '}
                              {formatUnit(hoveredCell.count, unit)}
                            </span>
                            <span className={styles.tipSecondary}>
                              {cellLabels.formattedDates.get(hoveredCell.date) ??
                                formatCellDate(hoveredCell.date)}
                            </span>
                          </div>
                        </div>
                      </div>
                    </div>
                  </motion.div>
                )}
              </AnimatePresence>
            </div>
          </div>
        </div>
      )}

      <div className={styles.legend}>
        <span className={styles.caption}>
          <span className={styles.captionLong}>
            Click a day to inspect usage · Click a level swatch to pin highlight
          </span>
          <span className={styles.captionShort}>Tap a day or swatch to filter</span>
        </span>

        <div className={styles.scale} role="group" aria-label="Activity intensity legend">
          <span className={styles.legendText}>Less</span>
          <div className={styles.swatches}>
            {LEVELS.map((level) => {
              const isPinned = pinnedLevel === level;
              const isActive = activeHighlight === level;
              return (
                <button
                  key={level}
                  type="button"
                  className={styles.swatch}
                  data-level={level}
                  data-active={isActive ? 'true' : undefined}
                  aria-pressed={isPinned}
                  aria-label={`Highlight activity level ${level}`}
                  onMouseEnter={() => setPreviewLevel(level)}
                  onMouseLeave={() => setPreviewLevel(null)}
                  onFocus={() => setPreviewLevel(level)}
                  onBlur={() => setPreviewLevel(null)}
                  onClick={() => {
                    if (pinnedLevel === level) {
                      setPinnedLevel(null);
                      setPreviewLevel(null);
                    } else {
                      setPinnedLevel(level);
                    }
                  }}
                />
              );
            })}
          </div>
          <span className={styles.legendText}>More</span>
        </div>
      </div>
    </section>
  );
}

export default ActivityHeatmap;
