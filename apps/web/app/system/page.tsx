import type { Metadata } from "next";
import { SystemStatus } from "@/components/system-status";

export const metadata: Metadata = { title: "Trạng thái hệ thống" };

export default function SystemPage() {
  return <SystemStatus />;
}
