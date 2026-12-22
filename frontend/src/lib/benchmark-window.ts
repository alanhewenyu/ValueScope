// Automatic snapshots are dated the Beijing morning after the pricing day.
export function snapshotCloseDate(date: string) {
  const day = new Date(date + "T12:00:00Z");
  day.setUTCDate(day.getUTCDate() - 1);
  return day.toISOString().slice(0, 10);
}

export { benchmarkWindow } from "./portfolio-comparison";
