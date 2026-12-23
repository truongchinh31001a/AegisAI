import type { Metadata, Viewport } from "next";
import { AppShell } from "@/components/app-shell";
import { THEME_INIT_SCRIPT } from "@/lib/theme";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "AegisAI · Không gian khám phá", template: "%s · AegisAI" },
  description:
    "Không gian hỏi đáp AI cục bộ bằng tiếng Việt. Bản thử nghiệm AegisAI với Ollama.",
  robots: { index: false, follow: false },
};

export const viewport: Viewport = { themeColor: "#f6f8fc" };

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="vi" suppressHydrationWarning>
      <head>
        <script
          id="aegis-theme-init"
          dangerouslySetInnerHTML={{ __html: THEME_INIT_SCRIPT }}
        />
      </head>
      <body>
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
