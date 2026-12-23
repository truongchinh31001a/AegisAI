"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import {
  Activity,
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  CircleHelp,
  FlaskConical,
  Menu,
  MessageSquare,
  Plus,
  X,
} from "lucide-react";
import { useState } from "react";
import { BrandMark } from "./brand";
import { ThemeSwitcher } from "./theme-switcher";
import {
  ConversationProvider,
  useConversations,
} from "./conversation-provider";
import { ConversationHistory } from "./conversation-history";
import {
  readinessLabel,
  ServiceProvider,
  useServices,
} from "./service-provider";

const navigation = [
  { href: "/", label: "Trợ lý AI", icon: MessageSquare },
  { href: "/system", label: "Trạng thái hệ thống", icon: Activity },
  { href: "/guide", label: "Hướng dẫn sử dụng", icon: BookOpen },
];

function Shell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const navigationPath = pathname === "/demo" ? "/" : pathname;
  const [menuOpen, setMenuOpen] = useState(false);
  const { store } = useConversations();
  const { health, readiness, checkedAt } = useServices();
  const ready = readiness?.status === "ready";
  const title =
    navigation.find((item) => item.href === navigationPath)?.label ??
    "Không tìm thấy trang";

  return (
    <div className="app-shell">
      <a className="skip-link" href="#main-content">
        Đến nội dung chính
      </a>
      {menuOpen && (
        <button
          className="sidebar-scrim"
          aria-label="Đóng menu điều hướng"
          onClick={() => setMenuOpen(false)}
        />
      )}
      <aside
        className={`sidebar ${menuOpen ? "is-open" : ""}`}
        aria-label="Điều hướng chính"
      >
        <Link href="/" className="brand" onClick={() => setMenuOpen(false)}>
          <BrandMark />
          <span>
            Aegis<span className="brand-ai">AI</span>
            <small>INTELLIGENCE WORKSPACE</small>
          </span>
        </Link>
        <button
          className="icon-button mobile-close"
          aria-label="Đóng menu"
          onClick={() => setMenuOpen(false)}
        >
          <X size={20} />
        </button>
        <div className="workspace-selector">
          <span className="workspace-avatar">A</span>
          <span>
            Không gian cá nhân<small>Local workspace</small>
          </span>
        </div>
        <Link
          href="/?new=1"
          className="new-question"
          onClick={() => {
            store.newConversation();
            window.dispatchEvent(new Event("aegis:new-question"));
            setMenuOpen(false);
          }}
        >
          <Plus size={18} aria-hidden="true" /> Hội thoại mới{" "}
          <ArrowUpRight size={16} aria-hidden="true" />
        </Link>
        <p className="nav-label">KHÔNG GIAN LÀM VIỆC</p>
        <nav>
          {navigation.map(({ href, label, icon: Icon }) => (
            <Link
              href={href}
              key={href}
              className={`nav-item ${navigationPath === href ? "active" : ""}`}
              aria-current={navigationPath === href ? "page" : undefined}
              onClick={() => setMenuOpen(false)}
            >
              <Icon size={18} strokeWidth={1.7} />
              {label}
              {navigationPath === href && <span className="nav-active-dot" />}
            </Link>
          ))}
        </nav>
        <ConversationHistory onSelect={() => setMenuOpen(false)} />
        <div className="sidebar-bottom">
          <div className="local-card">
            <span className="local-card-icon">
              <FlaskConical size={18} />
            </span>
            <strong>Không gian cho ý tưởng mới</strong>
            <p>Khám phá, viết và tư duy cùng trợ lý AI cục bộ.</p>
            <Link href="/guide" onClick={() => setMenuOpen(false)}>
              Tìm hiểu bản thử nghiệm <ArrowUpRight size={14} />
            </Link>
          </div>
          <Link
            href="/system"
            className="sidebar-health"
            onClick={() => setMenuOpen(false)}
          >
            <span className={`status-dot ${ready ? "ready" : ""}`} />
            <span>
              {readinessLabel(readiness, !checkedAt)}
              <small>
                {health
                  ? `${health.service} · v${health.version}`
                  : "Kết nối backend cục bộ"}
              </small>
            </span>
            <ChevronRight size={14} />
          </Link>
          <div className="sidebar-footer">
            <span className="user-avatar">LC</span>
            <div>
              Phiên cục bộ<small>Không cần tài khoản · Demo</small>
            </div>
            <span className="local-badge">LOCAL</span>
          </div>
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <div className="breadcrumb">
            <button
              className="icon-button mobile-menu"
              aria-label="Mở menu"
              aria-expanded={menuOpen}
              onClick={() => setMenuOpen(true)}
            >
              <Menu size={20} />
            </button>
            <span className="breadcrumb-root">Workspace</span>
            <ChevronRight size={13} />
            <span>{title}</span>
          </div>
          <div className="topbar-actions">
            <span className="environment">
              <span />
              LOCAL WORKSPACE
            </span>
            <span className="topbar-divider" />
            <ThemeSwitcher />
            <Link href="/guide" className="icon-button" aria-label="Trợ giúp">
              <CircleHelp size={19} />
            </Link>
          </div>
        </header>
        <main id="main-content" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}

export function AppShell({ children }: { children: React.ReactNode }) {
  return (
    <ConversationProvider>
      <ServiceProvider>
        <Shell>{children}</Shell>
      </ServiceProvider>
    </ConversationProvider>
  );
}
