import { expect, test } from '@playwright/test';

test('customer resolves a damaged kettle across two turns, through the gateway only', async ({ page }) => {
  const hosts = new Set<string>();
  page.on('request', (r) => hosts.add(new URL(r.url()).host));
  const box = page.getByRole('textbox', { name: 'Message' });

  await page.goto('/');
  await box.fill('My kettle arrived with a cracked jug');
  await box.press('Enter');
  await expect(page.getByText('Waiting for you')).toBeVisible();
  await expect(page.getByText('Could you share your order ID')).toBeVisible();

  await box.fill("Sorry, it's ORD-1002");
  await page.getByRole('button', { name: 'Send' }).click();
  await expect(page.getByText('Resolved')).toBeVisible();
  await expect(page.getByText(/refunded INR 2,499\.00/)).toBeVisible();
  await expect(page.getByText(/^Refund RFD-[0-9A-F]{8}$/)).toBeVisible();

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
