import { getToken } from "next-auth/jwt";
import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";

/** Emails allowed to access /admin/* routes */
const ADMIN_EMAILS = [
  'avenidalegal.2024@gmail.com',
  'info@avenidalegal.com',
  'rodolfo@avenidalegal.lat',
];

/**
 * The app's public address is formar.avenidalegal.com (2026-12-04). NEXTAUTH_URL
 * points there, so a sign-in started on the old vercel.app host would set its
 * state cookie on one domain and come back on the other ("State cookie was
 * missing"). Pages on the old host therefore move to the new one. /api stays
 * where it is: the Stripe webhook and other callers POST to the old host and do
 * not follow redirects.
 */
const OLD_HOST = 'company-formation-questionnaire.vercel.app';
const NEW_ORIGIN = 'https://formar.avenidalegal.com';

export async function middleware(request: NextRequest) {
  const { pathname, search } = request.nextUrl;

  if (request.headers.get('host') === OLD_HOST && !pathname.startsWith('/api/')) {
    return NextResponse.redirect(`${NEW_ORIGIN}${pathname}${search}`, 308);
  }

  if (!pathname.startsWith('/client') && !pathname.startsWith('/admin')) {
    return NextResponse.next();
  }

  // Get session token (works with both secure and non-secure cookies)
  const token = await getToken({
    req: request,
    secret: process.env.AUTH_SECRET,
    cookieName:
      process.env.NODE_ENV === 'production'
        ? '__Secure-next-auth.session-token'
        : 'next-auth.session-token',
  });

  const isAuthenticated = !!token;

  // --- Protected routes: require authentication ---
  if (pathname.startsWith('/client') || pathname.startsWith('/admin')) {
    if (!isAuthenticated) {
      const signInUrl = new URL('/signin', request.url);
      signInUrl.searchParams.set('callbackUrl', pathname);
      return NextResponse.redirect(signInUrl);
    }
  }

  // --- Admin routes: require admin email ---
  if (pathname.startsWith('/admin')) {
    const email = ((token as any)?.user?.email || (token as any)?.email || '').toLowerCase().trim();
    if (!ADMIN_EMAILS.includes(email)) {
      // Non-admin user trying to access admin panel → send to client dashboard
      return NextResponse.redirect(new URL('/client', request.url));
    }
  }

  return NextResponse.next();
}

export const config = {
  // Every page (for the old-host redirect); static assets and /api excluded.
  matcher: ['/((?!api/|_next/|favicon.ico|.*\\.[a-zA-Z0-9]+$).*)'],
};
