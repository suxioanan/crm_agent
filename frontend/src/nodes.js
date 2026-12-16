import {
  Search,
  ClipboardCheck,
  Filter,
  ScanText,
  Database,
  ChartNoAxesColumn,
  UserRoundCheck,
} from "lucide-react";

export const icons = [
  ClipboardCheck,
  Search,
  ScanText,
  Filter,
  ChartNoAxesColumn,
  Database,
  UserRoundCheck,
];
export const fmt = (x) =>
  x < 0.1
    ? "< 0.1 ms"
    : x > 1000
      ? (x / 1000).toFixed(2) + " s"
      : Number(x || 0).toFixed(1) + " ms";
