import Link from "next/link";
import { ArrowLeft, Search } from "lucide-react";

export default function NotFound() {
  return (
    <div className="empty-state">
      <Search size={32} />
      <span className="eyebrow">404 · KHÔNG TÌM THẤY</span>
      <h1>Trang này chưa có trong workspace.</h1>
      <p>Quay về trợ lý để tiếp tục khám phá.</p>
      <Link className="primary-button" href="/">
        <ArrowLeft size={16} /> Về trợ lý AI
      </Link>
    </div>
  );
}
