"use client";

import { useState, useSyncExternalStore } from "react";
import Image from "next/image";
import { usePathname } from "next/navigation";
import { useI18n } from "@/lib/i18n";

function subscribeYear(notify: () => void) {
  const timer = window.setInterval(notify, 60000);
  return () => window.clearInterval(timer);
}

export default function Footer() {
  const { t, locale } = useI18n();
  const year = useSyncExternalStore(subscribeYear,
    () => new Date(Date.now() + 8 * 3600000).getUTCFullYear(), () => 0);
  const home = usePathname() === "/";
  const [showQR, setShowQR] = useState(false);
  const disclaimer = (
    <p className="text-xs leading-relaxed">
      <strong className="text-gray-500 dark:text-gray-400">{t.disclaimerTitle}{locale === "zh" ? "：" : ": "}</strong>
      {t.disclaimerBody}
    </p>
  );

  return (
    <>
      <footer className={`border-t border-gray-200 dark:border-gray-800 ${home ? "shrink-0" : "mt-16"}`}>
        <div className={home
          ? "space-y-3 px-[var(--home-gutter)] pt-4 pb-[max(1rem,env(safe-area-inset-bottom))] text-slate-500 dark:text-slate-400"
          : "mx-auto max-w-7xl space-y-4 px-4 py-8 text-gray-400 dark:text-gray-500"}>
          {home ? (
            <div className="home-disclaimer">
              {disclaimer}
              <details className="hidden text-xs leading-relaxed">
                <summary className="cursor-pointer">
                  <span className="font-medium">{t.disclaimerTitle}</span>
                  {locale === "zh" ? "　仅供学习研究，不构成投资建议。" : " · For research only. Not investment advice."}
                </summary>
                <p className="mt-2">{t.disclaimerBody}</p>
              </details>
            </div>
          ) : disclaimer}

          {!home && <div className="border-t border-gray-100 dark:border-gray-800/50" />}

          {/* Copyright + Contact */}
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-2 text-xs">
            <span>{year ? t.copyright(year) : "© ValueScope"}</span>
            <div className="flex items-center gap-3">
              <a
                href="https://jianshan.co"
                target="_blank"
                rel="noopener noreferrer"
                className="hover:text-gray-600 dark:hover:text-gray-300 transition-colors"
              >
                {t.contactBlog}
              </a>
              <span className="text-gray-300 dark:text-gray-700">·</span>
              <button
                type="button"
                onClick={() => setShowQR(true)}
                className="hover:text-gray-600 dark:hover:text-gray-300 transition-colors cursor-pointer"
              >
                {t.contactWeChat}
              </button>
              <span className="text-gray-300 dark:text-gray-700">·</span>
              <a
                href="mailto:alanhe@icloud.com"
                className="hover:text-gray-600 dark:hover:text-gray-300 transition-colors"
              >
                {t.contactEmail}
              </a>
            </div>
          </div>
        </div>
      </footer>

      {/* WeChat QR Code Modal */}
      {showQR && (
        <div
          className="fixed inset-0 z-[200] flex items-center justify-center bg-black/50 backdrop-blur-sm"
          onClick={() => setShowQR(false)}
        >
          <div
            className="bg-white dark:bg-gray-900 rounded-2xl shadow-2xl p-6 max-w-xs w-full mx-4 text-center"
            onClick={(e) => e.stopPropagation()}
          >
            <p className="text-sm font-medium text-gray-700 dark:text-gray-300 mb-4">
              {t.wechatScanToFollow}
            </p>
            <div className="bg-white rounded-xl p-3 inline-block">
              <Image
                src="https://jianshan.co/images/wechat-qrcode-v2.jpg"
                alt="WeChat QR Code"
                width={220}
                height={220}
                className="rounded-lg"
                unoptimized
              />
            </div>
            <button
              type="button"
              onClick={() => setShowQR(false)}
              className="mt-4 text-xs text-gray-400 hover:text-gray-600 dark:hover:text-gray-300 transition-colors"
            >
              ✕
            </button>
          </div>
        </div>
      )}
    </>
  );
}
