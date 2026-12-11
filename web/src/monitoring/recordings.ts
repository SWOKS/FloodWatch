import type { Run } from "../shared/api";

const demoRunIds = [
  "run-2026-11-21-coverage-001",
  "run-2026-11-21-scenario-002",
] as const;

const presentations = new Map([
  [demoRunIds[0], {
    title: "Демонстрация детектора",
    description: "Полные окна показывают обычную нагрузку, всплеск с тревогами и тишину после него.",
  }],
  [demoRunIds[1], {
    title: "Проверка неизвестной полноты",
    description: "В журнале виден всплеск. Базовый метод оставляет окна с неизвестной полнотой без оценки.",
  }],
  ["run-2026-11-11-combined-001", {
    title: "Ранний сбор с двух источников",
    description: "Первые наблюдения двух журналов. В записи есть пропуски и нет окон с подтверждённой полнотой.",
  }],
  ["run-2026-11-21-coverage-failure-001", {
    title: "Проверка сбоев сбора",
    description: "Остановка источника и разрыв чтения. На этой записи можно сравнить подтверждённый ноль с пропуском.",
  }],
]);

export function recordingPresentation(run: Run) {
  return presentations.get(run.run_id) ?? {
    title: run.run_id,
    description: "Дополнительная запись из локального каталога.",
  };
}

export function groupRecordings(runs: Run[]) {
  const demo = demoRunIds.flatMap((id) => runs.filter((run) => run.run_id === id));
  const archive = runs.filter((run) => !demo.some(({ run_id }) => run_id === run.run_id));
  return { demo, archive };
}
