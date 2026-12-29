import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** Joins CSS class names; when two Tailwind classes clash ("p-2" and "p-4"), the later one wins. */
export function cn(...classes: ClassValue[]) {
  return twMerge(clsx(classes));
}

const SPECIAL: Record<string, string> = { mri: "MRI", x_ray: "X-ray", ct_scan: "CT scan", follow_up: "Follow-up", no_show: "No-show" };

/** "annual_physical" -> "Annual physical", "mri" -> "MRI". */
export function label(value: string): string {
  if (SPECIAL[value]) return SPECIAL[value];
  const words = value.replace(/[_-]/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function usd(amount: number): string {
  return `$${amount.toFixed(0)}`;
}

/** A timestamp from the server, in the viewer's local time. */
export function dateTime(value: string | null): string {
  if (!value) return "—";
  return new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/** 2026-10-21 -> "Wed 21 Oct" (the date is a calendar day, so no time-zone conversion). */
export function shortDay(isoDay: string): string {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });
}

/** 2026-10-21 -> "Oct 21": short enough for a chart axis. */
export function axisDay(isoDay: string): string {
  const [year, month, day] = isoDay.split("-").map(Number);
  return new Date(year, month - 1, day).toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

/** The hour part of "2026-10-27T09:00-07:00": "09:00" (already in hospital time). */
export function clock(startsAt: string): string {
  return startsAt.slice(11, 16);
}

/** The day part of "2026-10-27T09:00-07:00": "2026-10-27". */
export function dayOf(startsAt: string): string {
  return startsAt.slice(0, 10);
}

export function addDays(isoDay: string, days: number): string {
  const [year, month, day] = isoDay.split("-").map(Number);
  const moved = new Date(Date.UTC(year, month - 1, day + days));
  return moved.toISOString().slice(0, 10);
}

export function todayIso(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}
