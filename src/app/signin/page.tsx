"use client";
import { useEffect, useState } from "react";
import { signIn } from "next-auth/react";
import Image from "next/image";
import Link from "next/link";

export default function SignInPage() {
  // Auto-start Auth0 once per callbackUrl unless we came back with an error.
  // It must go through signIn(): NextAuth only starts a provider on a POST with
  // its CSRF token. The old code did a GET to /api/auth/signin/auth0, which
  // NextAuth answers with "?error=auth0", so every signed-out visit to /client
  // landed on an error message (found 2026-12-04). It runs in an effect because
  // reading window during render made server and client HTML differ (React #418).
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const callbackUrl = params.get("callbackUrl") || "/";
    const err = params.get("error");
    setError(err);
    if (err) return;
    const attemptKey = `auth_attempt_${callbackUrl}`;
    if (sessionStorage.getItem(attemptKey)) return;
    sessionStorage.setItem(attemptKey, "1");
    void signIn("auth0", { callbackUrl });
  }, []);

  return (
    <main className="min-h-screen flex items-center justify-center bg-gray-50 p-6">
      <div className="w-full max-w-md">
        <div className="bg-white shadow-sm rounded-2xl p-8 border border-gray-100">
          <div className="flex flex-col items-center text-center">
            <Image src="/logo.svg" alt="Avenida Legal" width={56} height={56} className="mb-3" />
            <h1 className="text-2xl font-semibold text-gray-900">Iniciar sesión</h1>
            <p className="text-sm text-gray-600 mt-1">Autentícate con tu cuenta para continuar.</p>
          </div>

          <div className="mt-8 space-y-3">
            <button
              type="button"
              onClick={() => {
                const params = new URLSearchParams(window.location.search);
                const callbackUrl = params.get("callbackUrl") || "/";
                void signIn("auth0", { callbackUrl });
              }}
              className="w-full inline-flex items-center justify-center gap-2 rounded-xl bg-brand-600 text-white px-4 py-2.5 hover:bg-brand-700 focus:outline-none focus:ring-2 focus:ring-brand-500"
            >
              Continuar con Auth0
            </button>
            {/* Show error if present to avoid silent loops */}
            {error ? (
              <p className="text-sm text-red-600 text-center">Error de autenticación: {error}. Intenta nuevamente.</p>
            ) : null}
          </div>

          <p className="text-xs text-gray-500 mt-6 text-center">
            ¿Necesitas ayuda?{" "}
            <Link href="/" className="text-brand-600 hover:underline">Volver al inicio</Link>
          </p>
        </div>

        <p className="text-[11px] text-gray-400 mt-4 text-center">
          Al continuar aceptas nuestros Términos y la Política de Privacidad.
        </p>
      </div>
    </main>
  );
}