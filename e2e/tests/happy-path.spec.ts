import { expect, test } from '@playwright/test';

// Both projects (desktop, phone) share one ai-service and its in-memory orders, and an order
// can only be refunded once. So each project refunds its own order.
const REFUND_ORDER: Record<string, { id: string; amount: string }> = {
  desktop: { id: 'ORD-1002', amount: '2,499.00' },
  phone: { id: 'ORD-1003', amount: '4,999.00' },
};

test('customer gets a refund across two turns, through the gateway only', async ({ page }, info) => {
  const order = REFUND_ORDER[info.project.name];
  const hosts = new Set<string>();
  page.on('request', (r) => hosts.add(new URL(r.url()).host));
  const box = page.getByRole('textbox', { name: 'Message' });

  await page.goto('/');
  await box.fill('My item arrived damaged');
  await box.press('Enter');
  await expect(page.getByText('Waiting for you')).toBeVisible();
  await expect(page.getByText('Could you share your order ID')).toBeVisible();

  await box.fill(`Sorry, it's ${order.id}`);
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(page.getByText('Resolved')).toBeVisible();
  await expect(page.getByText(`refunded INR ${order.amount}`)).toBeVisible();
  const chip = page.getByText(/^Refund RFD-[0-9A-F]{8}$/);
  await expect(chip).toBeVisible();
  const reference = (await chip.textContent())!.replace('Refund ', '');

  // Asking again does not refund twice: the reply quotes the original reference.
  await box.fill(`My item from ${order.id} arrived damaged, please refund it`);
  await box.press('Enter');
  await expect(
    page.getByText(new RegExp(`${order.id} has already been refunded: INR ${order.amount}.*reference ${reference}`)),
  ).toBeVisible();

  // Suggested action -> escalation with a visible ESC- reference
  await page.getByRole('button', { name: 'Talk to a human' }).click();
  await expect(page.getByTestId('escalation-ticket')).toHaveText(/^ESC-\d{5}$/);

  // The browser only ever talked to its own origin (the gateway via /api), never the ai-service.
  expect([...hosts]).toEqual(['localhost:4173']);
});

test('the stream shows tool progress before the reply', async ({ page }) => {
  await page.goto('/');
  const seen: string[] = [];
  page.on('response', async (r) => {
    if (r.url().endsWith('/api/chat/stream')) seen.push(await r.text());
  });
  await page.getByRole('button', { name: 'My headphones (ORD-1001) arrived cracked' }).click();
  await expect(page.getByText('Exchange confirmed')).toBeVisible();
  await expect.poll(() => seen.join('')).toContain('Checking stock');
  expect(seen.join('')).toMatch(/event: status[\s\S]*event: final/);
});
