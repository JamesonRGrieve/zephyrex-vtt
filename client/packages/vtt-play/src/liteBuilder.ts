// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The lite builder (the operator, 2026-12-08, qq #92: "The lite builder, combat and sheet read it"):
 * the server's rpg_builder creation routes over the lite traits store (liteTraits.ts), in its shapes.
 *
 * - options: the pack's ability score methods, the character's scores (their characteristic traits'
 *   values) and their kept roll;
 * - ability-roll: the pack's random generation (srd-5e: 4d6kh3 six times), rolled here and kept
 *   (VttAbilityRoll, the server's AbilityRollModel);
 * - abilities: set the scores by a method, checked against it (rpg_builder Abilities.check_scores);
 * - choices / choose: the pack's creation steps, each choice's options (the store's traits of that kind:
 *   the campaign's own, then the system's templates) and what the character has chosen.
 *
 * Lite is one person's app (the wiki's lite campaigns have no owner): its caller runs every table the
 * wiki shows them, so they have the server's GM rights (may redo scores, re-roll, change a choice).
 */
import { randomInt } from 'node:crypto';
import type { PersonTraitRow, TraitRow, TraitsPrisma } from './liteTraits';

/** A pack's ability_methods (the server's rpg_systems packs). */
export interface AbilityMethods {
  standard_array?: number[];
  point_buy?: { pool: number; costs: Record<string, number> };
  roll?: { formula: string; count: number };
  [other: string]: unknown;
}

export interface BuilderPack {
  system: string;
  characteristics?: { slug: string; name: string; short?: string }[];
  ability_methods?: AbilityMethods;
  creation?: { steps: { step: number; name: string; choices?: string[] }[] };
}

/** A refusal in the server's words: a 422 with its message. */
export class BuilderError extends Error {
  readonly status = 422;
}

/** Refuse scores that aren't one per ability or that the method doesn't allow (Abilities.check_scores). */
export function checkScores(
  methods: AbilityMethods,
  abilities: readonly string[],
  method: string,
  scores: Record<string, number>,
  rolled: readonly number[] = [],
): void {
  const given = Object.keys(scores);
  const missing = abilities.filter((slug) => !given.includes(slug)).sort();
  const extra = given.filter((slug) => !abilities.includes(slug)).sort();
  if (missing.length > 0 || extra.length > 0)
    throw new BuilderError(
      `give one score per ability (missing [${missing.map((one) => `'${one}'`).join(', ')}], unknown [${extra.map((one) => `'${one}'`).join(', ')}])`,
    );
  const values = Object.values(scores).map((value) => Math.trunc(Number(value)));
  const same = (a: readonly number[], b: readonly number[]): boolean =>
    a.length === b.length && [...a].sort((x, y) => x - y).every((value, at) => value === [...b].sort((x, y) => x - y)[at]);
  if (method === 'standard_array') {
    const array = methods.standard_array ?? [];
    if (!same(values, array)) throw new BuilderError(`the standard array is ${array.join(', ')}, each used once`);
  } else if (method === 'point_buy') {
    const buy = methods.point_buy ?? { pool: 0, costs: {} };
    const costs = new Map(Object.entries(buy.costs).map(([score, cost]) => [Number(score), Number(cost)]));
    if (values.some((value) => !costs.has(value))) {
      const known = [...costs.keys()];
      throw new BuilderError(`point buy scores are ${Math.min(...known)} to ${Math.max(...known)}`);
    }
    const spent = values.reduce((sum, value) => sum + costs.get(value)!, 0);
    if (spent > buy.pool) throw new BuilderError(`those cost ${spent} points; the pool is ${buy.pool}`);
  } else if (method === 'roll') {
    if (rolled.length === 0) throw new BuilderError('roll the scores first');
    if (!same(values, rolled)) throw new BuilderError(`use the rolled scores ${rolled.join(', ')}, each once`);
  } else {
    throw new BuilderError(`no method '${method}'`);
  }
}

const FORMULA = /^(\d+)d(\d+)(?:k([hl])(\d+))?$/i;

/** Roll a pack's generation formula (NdM, NdMkhK, NdMklK): its total and every die, kept and dropped. */
export function rollFormula(
  formula: string,
  die: (sides: number) => number = (sides) => randomInt(1, sides + 1),
): {
  total: number;
  dice: number[];
} {
  const match = FORMULA.exec(formula.replace(/\s+/g, ''));
  if (match === null) throw new BuilderError(`lite can't roll the pack's formula ${formula}`);
  const [count, sides] = [Number(match[1]), Number(match[2])];
  const dice = Array.from({ length: count }, () => die(sides));
  const ordered = [...dice].sort((a, b) => (match[3]?.toLowerCase() === 'l' ? a - b : b - a));
  const kept = match[3] === undefined ? dice : ordered.slice(0, Number(match[4]));
  return { total: kept.reduce((sum, one) => sum + one, 0), dice };
}

export interface AbilityRollRow {
  id: string;
  createdById: string;
  personId: string;
  /** The six totals, as JSON (an int array). */
  scores: string;
  /** Every die of each roll, as JSON (an array of int arrays). */
  dice: string;
  isUsed: boolean;
  createdAt: Date;
  updatedAt: Date;
}

/** The store's tables the builder uses: the traits store's, and the kept rolls. */
export interface BuilderPrisma extends TraitsPrisma {
  vttAbilityRoll: {
    findMany(args: { where?: Record<string, unknown>; orderBy?: unknown }): Promise<AbilityRollRow[]>;
    create(args: { data: Record<string, unknown> }): Promise<AbilityRollRow>;
    update(args: { where: { id: string }; data: Record<string, unknown> }): Promise<AbilityRollRow>;
  };
}

/** The character the builder works on: their id, campaign and the campaign's pack. */
export interface BuilderSubject {
  personId: string;
  campaignId: string | null;
  pack: BuilderPack;
}

const rolledOut = (row: AbilityRollRow) => ({
  scores: JSON.parse(row.scores) as number[],
  dice: JSON.parse(row.dice) as number[][],
  used: row.isUsed,
});

const casefold = (text: string | null): string => (text ?? '').toLowerCase();
const byName = (a: TraitRow, b: TraitRow): number => {
  const [x, y] = [casefold(a.name), casefold(b.name)];
  return x < y ? -1 : x > y ? 1 : 0;
};

/** The traits of a kind a character in this campaign may take: the campaign's own, then the system's templates, by name. */
async function available(store: BuilderPrisma, subject: BuilderSubject, kind: string, slug?: string): Promise<TraitRow[]> {
  const bySlug = slug === undefined ? {} : { slug };
  const own =
    subject.campaignId === null
      ? []
      : await store.vttTrait.findMany({ where: { campaignId: subject.campaignId, kind, ...bySlug } });
  const system = await store.vttTrait.findMany({
    where: { gameSystemId: subject.pack.system, campaignId: null, kind, ...bySlug },
  });
  return [...own, ...system].sort(byName);
}

/** Each of the pack's characteristics with its trait (the campaign's own first) and the character's score. */
async function abilities(store: BuilderPrisma, subject: BuilderSubject) {
  const found: { slug: string; name: string; short: string | null; trait: TraitRow | null; score: number | null }[] = [];
  for (const one of subject.pack.characteristics ?? []) {
    const [trait] = [
      ...(await available(store, subject, 'characteristic', one.slug)),
      ...(await available(store, subject, 'attribute', one.slug)),
    ];
    const rows =
      trait === undefined
        ? []
        : await store.vttPersonTrait.findMany({ where: { personId: subject.personId, traitId: trait.id } });
    const values = rows.map((row) => row.value).filter((value): value is number => value !== null);
    found.push({
      slug: one.slug,
      name: one.name,
      short: one.short ?? null,
      trait: trait ?? null,
      score: values.length > 0 ? Math.max(...values) : null,
    });
  }
  return found;
}

async function lastRoll(store: BuilderPrisma, personId: string): Promise<AbilityRollRow | null> {
  const rows = await store.vttAbilityRoll.findMany({ where: { personId } });
  rows.sort((a, b) => a.createdAt.getTime() - b.createdAt.getTime());
  return rows.at(-1) ?? null;
}

function methodsOf(pack: BuilderPack): AbilityMethods {
  if (pack.ability_methods === undefined) throw new BuilderError(`${pack.system}'s pack has no ability score methods yet`);
  return pack.ability_methods;
}

/** POST /v1/builder/options's builder: the methods, the scores and any kept roll. */
export async function builderOptions(store: BuilderPrisma, subject: BuilderSubject) {
  const methods = methodsOf(subject.pack);
  const found = await abilities(store, subject);
  const rolled = await lastRoll(store, subject.personId);
  return {
    person_id: subject.personId,
    system: subject.pack.system,
    gm: true,
    abilities: found.map(({ slug, name, short, score }) => ({ slug, name, short, score })),
    methods,
    rolled: rolled === null ? null : rolledOut(rolled),
    can_set: true,
  };
}

/** POST /v1/builder/ability-roll: the kept roll, or a new one when asked `again` (or there is none). */
export async function rollAbilities(
  store: BuilderPrisma,
  subject: BuilderSubject,
  again: boolean,
  owner: string,
  die?: (sides: number) => number,
) {
  const methods = methodsOf(subject.pack);
  const existing = await lastRoll(store, subject.personId);
  if (existing !== null && !again) return rolledOut(existing);
  const spec = methods.roll;
  if (spec === undefined) throw new BuilderError(`${subject.pack.system}'s pack has no random generation`);
  const scores: number[] = [];
  const every: number[][] = [];
  for (let at = 0; at < Number(spec.count); at += 1) {
    const rolled = rollFormula(spec.formula, die);
    scores.push(rolled.total);
    every.push(rolled.dice);
  }
  await store.vttAbilityRoll.create({
    data: { personId: subject.personId, scores: JSON.stringify(scores), dice: JSON.stringify(every), createdById: owner },
  });
  return { scores, dice: every, used: false };
}

/** POST /v1/builder/abilities: set the scores by a method, checked, as the characteristics' values. */
export async function setAbilities(
  store: BuilderPrisma,
  subject: BuilderSubject,
  method: string,
  scores: Record<string, number>,
  owner: string,
) {
  const methods = methodsOf(subject.pack);
  const found = await abilities(store, subject);
  const rolled = method === 'roll' ? await lastRoll(store, subject.personId) : null;
  checkScores(
    methods,
    found.map((one) => one.slug),
    method,
    scores,
    rolled === null ? [] : (JSON.parse(rolled.scores) as number[]),
  );
  const unknown = found.filter((one) => one.trait === null).map((one) => one.name);
  if (unknown.length > 0) throw new BuilderError(`the store has no trait for ${unknown.join(', ')}`);
  for (const one of found) {
    const value = Math.trunc(Number(scores[one.slug]));
    const [live] = await store.vttPersonTrait.findMany({ where: { personId: subject.personId, traitId: one.trait!.id } });
    if (live === undefined)
      await store.vttPersonTrait.create({
        data: { personId: subject.personId, traitId: one.trait!.id, value, createdById: owner },
      });
    else await store.vttPersonTrait.update({ where: { id: live.id }, data: { value, updatedById: owner } });
  }
  if (rolled !== null) await store.vttAbilityRoll.update({ where: { id: rolled.id }, data: { isUsed: true } });
  return builderOptions(store, subject);
}

function stepsOf(pack: BuilderPack) {
  if (pack.creation === undefined) throw new BuilderError(`${pack.system}'s pack has no creation steps yet`);
  return pack.creation.steps;
}

const optionOut = (trait: TraitRow) => ({
  trait_id: trait.id,
  name: trait.name || 'Unnamed',
  description: trait.description,
});

/** The character's live rows of a kind, each with its trait. */
async function chosen(store: BuilderPrisma, personId: string, kind: string): Promise<[PersonTraitRow, TraitRow][]> {
  const found: [PersonTraitRow, TraitRow][] = [];
  for (const row of await store.vttPersonTrait.findMany({ where: { personId } })) {
    const trait = await store.vttTrait.findUnique({ where: { id: row.traitId } });
    if (trait !== null && trait.kind === kind) found.push([row, trait]);
  }
  return found;
}

/** POST /v1/builder/choices's builder: the pack's creation steps, each choice's options and what's chosen. */
export async function builderChoices(store: BuilderPrisma, subject: BuilderSubject) {
  const steps = [];
  for (const step of stepsOf(subject.pack)) {
    const choices = [];
    for (const kind of step.choices ?? []) {
      const [taken] = await chosen(store, subject.personId, kind);
      choices.push({
        kind,
        chosen: taken === undefined ? null : optionOut(taken[1]),
        options: (await available(store, subject, kind)).map(optionOut),
      });
    }
    steps.push({ step: Number(step.step), name: step.name, choices });
  }
  return { person_id: subject.personId, system: subject.pack.system, gm: true, steps };
}

/** POST /v1/builder/choose: record a creation choice (one per kind; the caller may change it). */
export async function choose(store: BuilderPrisma, subject: BuilderSubject, kind: string, traitId: string, owner: string) {
  const kinds = new Set(stepsOf(subject.pack).flatMap((step) => step.choices ?? []));
  if (!kinds.has(kind)) throw new BuilderError(`${subject.pack.system}'s creation has no '${kind}' choice`);
  if (!(await available(store, subject, kind)).some((trait) => trait.id === traitId))
    throw new BuilderError(`That isn't a ${kind} this campaign offers`);
  for (const [row] of await chosen(store, subject.personId, kind))
    await store.vttPersonTrait.delete({ where: { id: row.id } });
  await store.vttPersonTrait.create({ data: { personId: subject.personId, traitId, createdById: owner } });
  return builderChoices(store, subject);
}
