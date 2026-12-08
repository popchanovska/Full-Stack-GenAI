/**
 * Schema for the GitHub `issues` webhook event.
 *
 * Only the fields we store are declared, and zod strips the rest. That is the
 * point: GitHub adds fields to these payloads regularly, and several of the
 * ones it does send are controlled by whoever opened the issue. Declaring a
 * narrow shape means untrusted input reaches the database as a known set of
 * typed columns and nothing else.
 */
import { z } from 'zod';

const actor = z.object({ login: z.string() });

export const issuesEventSchema = z.object({
  action: z.string(),
  issue: z.object({
    number: z.number().int().nonnegative(),
    node_id: z.string(),
    title: z.string(),
    body: z.string().nullish(),
    user: actor.nullish(),
    state: z.string(),
    labels: z.array(z.object({ name: z.string() })).default([]),
    created_at: z.string(),
    updated_at: z.string(),
  }),
  repository: z.object({
    name: z.string(),
    owner: actor,
  }),
  // Absent when the event comes from somewhere other than an installation.
  installation: z.object({ id: z.number().int() }).nullish(),
});

export type IssuesEvent = z.infer<typeof issuesEventSchema>;

/**
 * Actions that change issue state worth mirroring. Anything else — `assigned`,
 * `milestoned`, `deleted` and the rest — is recorded in webhook_deliveries and
 * ignored, so the delivery log still shows it arrived.
 */
export const HANDLED_ACTIONS: ReadonlySet<string> = new Set([
  'opened',
  'edited',
  'reopened',
  'closed',
  'labeled',
  'unlabeled',
]);
