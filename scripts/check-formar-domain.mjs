/**
 * Checks, in a real browser, that the questionnaire is reachable at its public
 * address and that avenidalegal.com sends clients there (set up 2026-12-04).
 *
 *   node scripts/check-formar-domain.mjs          (headless)
 *   HEADED=1 node scripts/check-formar-domain.mjs
 *
 * Needs no account. It stops at the Auth0 page: signing in is checked by the
 * replay script with a human (scripts/replay-antonio-2026-09-29.mjs).
 * Screenshots go to Downloads/formar-check-<time>/. Exit 1 on any failure.
 */
import { chromium } from 'playwright';
import { join } from 'path';
import { mkdirSync } from 'fs';

const NEW = 'https://formar.avenidalegal.com';
const OLD = 'https://company-formation-questionnaire.vercel.app';
const SITE = 'https://avenidalegal.com';
const DIR = join(process.env.USERPROFILE || '.', 'Downloads', `formar-check-${Date.now()}`);
mkdirSync(DIR, { recursive: true });

// Pages whose "Comenzar ahora" must open the questionnaire, and a few that must not.
const FORMATION = [
  'formar-empresa-en-usa', 'formar-llce-en-florida', 'formar-llc-en-delaware',
  'formar-llc-en-wyoming', 'formar-llc-en-nevada', 'formar-una-c-corp-en-usa',
  'formar-una-sociedad-de-responsabilidad-limitada-llc',
  'formar-una-corporacion-sub-capitulo-s-en-los-estados-unidos',
];
const OTHER = ['registro-de-marca-comercial-en-us', 'inmigracion', ''];

const results = [];
const ok = (name, pass, detail = '') => {
  results.push({ name, pass, detail });
  console.log(`  ${pass ? 'PASS' : 'FAIL'}  ${name}${detail ? ' — ' + detail : ''}`);
};
let n = 0;
const shot = (page, label) => page.screenshot({ path: join(DIR, `${String(++n).padStart(2, '0')}_${label}.png`), fullPage: false });

const browser = await chromium.launch({ headless: !process.env.HEADED });
const ctx = await browser.newContext({ viewport: { width: 1400, height: 900 } });
const page = await ctx.newPage();
page.setDefaultTimeout(45000);
// The form asks "Leave site?" (beforeunload) when it hands off to Auth0; a person clicks Leave.
let leaveDialogs = 0;
page.on('dialog', d => { if (d.type() === 'beforeunload') leaveDialogs++; d.accept(); });
const consoleErrors = [];
page.on('console', m => { if (m.type() === 'error' && page.url().startsWith(NEW)) consoleErrors.push(m.text()); });
page.on('pageerror', e => { if (page.url().startsWith(NEW)) consoleErrors.push(`${page.url()} :: ${String(e).slice(0, 60)}`); });

console.log(`Screenshots -> ${DIR}\n`);

console.log('== Website buttons (formation pages -> questionnaire)');
for (const slug of FORMATION) {
  await page.goto(`${SITE}/${slug}/`, { waitUntil: 'domcontentloaded' });
  const btn = page.locator('a.primary-button', { hasText: 'Comenzar ahora' }).first();
  await btn.scrollIntoViewIfNeeded();
  await Promise.all([page.waitForURL(u => u.toString().startsWith(NEW), { timeout: 45000 }).catch(() => {}), btn.click()]);
  await page.waitForLoadState('networkidle').catch(() => {});
  const landed = page.url();
  const formVisible = await page.getByText(/Nombre de la empresa|Tipo de entidad/i).first().isVisible().catch(() => false);
  await shot(page, `click_${slug}`);
  ok(`${slug}: button opens the questionnaire`, landed.startsWith(NEW) && formVisible, landed);
}

console.log('\n== Website buttons (other services stay on /contacto/)');
for (const slug of OTHER) {
  await page.goto(`${SITE}/${slug}${slug ? '/' : ''}`, { waitUntil: 'domcontentloaded' });
  const href = await page.locator('a.primary-button', { hasText: 'Comenzar ahora' }).first().getAttribute('href');
  ok(`${slug || 'home'}: button goes to contacto`, href === `${SITE}/contacto/`, href);
}

console.log('\n== Old address forwards to the new one');
for (const path of ['/', '/client']) {
  await page.goto(OLD + path, { waitUntil: 'domcontentloaded' });
  ok(`old ${path} -> new address`, page.url().startsWith(NEW), page.url());
}
const api = await page.request.get(`${OLD}/api/auth/providers`, { maxRedirects: 0 });
ok('old /api is NOT forwarded (Stripe webhook keeps working)', api.status() === 200, `HTTP ${api.status()}`);
const hook = await page.request.post(`${OLD}/api/webhooks/stripe`, { data: {}, maxRedirects: 0 });
ok('Stripe webhook answers on the old address', hook.status() === 400, `HTTP ${hook.status()} (400 = rejects unsigned call)`);

console.log('\n== New address');
const res = await page.goto(NEW, { waitUntil: 'networkidle' });
ok('home loads over HTTPS', res?.status() === 200, `HTTP ${res?.status()}`);
await shot(page, 'formar_home');

// Fill step 1 the way a client would, then Continuar: an anonymous client is
// sent to Auth0, whose page must load (it rejects an unknown callback URL).
await page.locator('select[name="company.formationState"]').selectOption('Florida').catch(() => {});
const toggle = (group, option) => page
  .locator(`[role="radiogroup"][aria-label="${group}"]`).filter({ visible: true }).first()
  .locator(`[role="radio"][aria-label="${option}"]`).click();
const type = (loc, text) => loc.filter({ visible: true }).first().fill(text);
await toggle('Tipo de entidad', 'LLC');
await type(page.getByPlaceholder('Nombre de la empresa', { exact: true }), 'FORMAR CHECK');
await toggle('Cuenta con dirección en USA', 'No');
await toggle('Cuenta con número de teléfono USA', 'No');
await type(page.locator('input[name="forwardPhone"]'), '3055550100');
await type(page.locator('textarea[name="company.businessPurpose"]'), 'Consulting');
await shot(page, 'formar_step1_filled');
await page.getByRole('button', { name: 'Continuar', exact: true }).last().click();
// Step 1 is anonymous by design; the app asks for an account from step 2 on.
// "Guardar y continuar más tarde" sends an anonymous client straight to Auth0.
const onStep2 = await page.getByText('PROPIETARIOS').first().isVisible().catch(() => false);
ok('step 1 -> step 2 without an account', onStep2);
await page.getByRole('button', { name: 'Guardar y continuar más tarde' }).filter({ visible: true }).first().click();
await page.waitForURL(/auth0\.com/, { timeout: 30000 }).catch(() => {});
await page.waitForLoadState('networkidle').catch(() => {});
const onAuth0 = page.url().includes('auth0.com');
const auth0Error = await page.getByText(/callback url mismatch|invalid_request|something went wrong/i).count();
await shot(page, 'auth0_page');
ok('Guardar y continuar sends an anonymous client to Auth0', onAuth0, page.url().slice(0, 80));
ok('Auth0 accepts the new address (no error page)', onAuth0 && auth0Error === 0,
   onAuth0 ? (await page.title()) : '');
const ru = new URL(page.url()).searchParams.get('redirect_uri') || '';
// Universal Login drops redirect_uri from its own URL; the state carries it. The
// page loading without error is the proof, so this is informational.
if (ru) ok('callback is on the new address', ru.startsWith(NEW), ru);

console.log(`  info  "Leave site?" dialogs on the way to Auth0: ${leaveDialogs}`);
// A signed-out client opening their dashboard must reach Auth0, not an error.
// Fresh context: the sign-in page starts Auth0 only once per browser session.
{
  const c2 = await browser.newContext();
  const p2 = await c2.newPage();
  p2.on('pageerror', e => consoleErrors.push(`${p2.url()} :: ${String(e).slice(0, 60)}`));
  await p2.goto(`${NEW}/client`, { waitUntil: 'domcontentloaded' });
  await p2.waitForURL(/auth0\.com/, { timeout: 30000 }).catch(() => {});
  await p2.waitForLoadState('networkidle').catch(() => {});
  await p2.screenshot({ path: join(DIR, `${String(++n).padStart(2, '0')}_client_signed_out.png`) });
  ok('signed-out /client goes to Auth0 login (no error page)', p2.url().includes('auth0.com'), p2.url().slice(0, 90));
  await c2.close();
}

ok('no JavaScript errors on the new address', consoleErrors.length === 0, consoleErrors.slice(0, 3).join(' | '));

await browser.close();
const failed = results.filter(r => !r.pass);
console.log(`\n${failed.length ? `FAIL: ${failed.length} of ${results.length}` : `PASS: all ${results.length} checks`}`);
console.log(`Screenshots: ${DIR}`);
process.exit(failed.length ? 1 : 0);
