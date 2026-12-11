import type { Coverage, Decision } from "./api";

const clock = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "UTC",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});
const date = new Intl.DateTimeFormat("ru-RU", {
  timeZone: "UTC",
  day: "numeric",
  month: "long",
  year: "numeric",
});
const number = new Intl.NumberFormat("ru-RU");

export const formatTime = (iso: string) => clock.format(new Date(iso));
export const formatDate = (iso: string) => date.format(new Date(iso));
export const formatNumber = (value: number) => number.format(value);

export const coverageLabel: Record<Coverage, string> = {
  complete: "Подтверждена",
  partial: "Частичная",
  unknown: "Неизвестна",
};

export const decisionLabel: Record<Decision, string> = {
  alert: "Тревога",
  normal: "Норма",
  unavailable: "Оценка недоступна",
};

export function message(error: unknown) {
  return error instanceof Error ? error.message : "Не удалось получить данные.";
}
