// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The lite edition's traits store (the operator, 2026-12-08, qq #92: "Add a lite traits store"): a
 * character's traits in the app's own database, through the app's Prisma client, whose schema carries
 * this package's fragment (prisma/vtt.prisma: VttTrait, VttPersonTrait). The same resources and rules
 * as the server's rpg_traits:
 *
 * - the srd-5e pack's templates (characteristics, skills, weapons, resources, saves), seeded from the
 *   pack as the server's migrations 005-008 seed them: system-wide (no campaign), once each, written
 *   as SYSTEM, a template already there left as it is;
 * - `trait` (GET /v1/trait: by slug, kind, game_system_id, campaign_id) and `person_trait` (GET, POST,
 *   PUT, DELETE /v1/person_trait), in the server's shapes, for a builder or the GM to write a sheet;
 * - `sheetSections`: a character's live traits as rpg_dice's character_sheet sorts them.
 *
 * A person is anyone the caller may read through the wiki's lite API (its access is the wiki's): a
 * person_trait for a person the wiki doesn't show them is a 404.
 */

/** A pack's fields the templates read (rpg_systems' pack format). */
export interface TemplatePack {
  system: string;
  source?: string;
  characteristics_cite?: string;
  characteristics?: { slug: string; name: string; short?: string }[];
  skills?: { slug: string; name: string; characteristic: string; cite?: string }[];
  weapons?: {
    slug: string;
    name: string;
    category?: string;
    melee?: boolean;
    damage?: string;
    damage_type?: string | null;
    properties?: string[];
  }[];
  resources?: { slug: string; name: string; cite?: string }[];
}

export interface TraitTemplate {
  kind: string;
  slug: string;
  name: string;
  description: string;
}

/** The packs whose templates are seeded: the server seeds srd-5e's (rpg_traits 005-008). */
export const TEMPLATE_PACKS: readonly string[] = ['srd-5e'];

/** Who writes the seeded templates: the server's SYSTEM user, by name. */
export const SYSTEM_OWNER = 'SYSTEM';

/** A pack's trait templates, as the server's migrations 005-008 derive them, in that order. */
export function templatesOf(pack: TemplatePack): TraitTemplate[] {
  const source = pack.source ?? pack.system;
  const characteristics = pack.characteristics ?? [];
  const names = new Map(characteristics.map((one) => [one.slug, one.name]));
  const found: TraitTemplate[] = characteristics.map((one) => ({
    kind: 'characteristic',
    slug: one.slug,
    name: one.name,
    description: `${one.name} (${one.short ?? one.slug}). ${source}, ${pack.characteristics_cite ?? ''}.`,
  }));
  for (const one of pack.skills ?? []) {
    found.push({
      kind: 'skill',
      slug: one.slug,
      name: one.name,
      description: `Governed by ${names.get(one.characteristic) ?? one.characteristic}. ${source}, ${one.cite ?? ''}.`,
    });
  }
  for (const one of pack.weapons ?? []) {
    const reach = one.melee ? 'melee' : 'ranged';
    const detail = [`${one.damage ?? ''} ${one.damage_type ?? ''}`.trim(), ...(one.properties ?? [])].join(', ');
    found.push({
      kind: 'weapon',
      slug: one.slug,
      name: one.name,
      description: `A ${one.category ?? ''} ${reach} weapon: ${detail}. ${source}, Equipment › Weapons.`,
    });
  }
  for (const one of pack.resources ?? []) {
    found.push({ kind: 'resource', slug: one.slug, name: one.name, description: `${source}, ${one.cite ?? ''}.` });
  }
  for (const one of characteristics) {
    found.push({
      kind: 'save',
      slug: `${one.slug}-save`,
      name: `${one.name} Saving Throw`,
      description: `Proficiency in ${one.name} saving throws. ${source}, Saving Throws.`,
    });
  }
  return found;
}

export interface TraitRow {
  id: string;
  createdById: string;
  name: string;
  description: string | null;
  kind: string | null;
  slug: string | null;
  gameSystemId: string | null;
  campaignId: string | null;
  defaultDurationSeconds: number | null;
  createdAt: Date;
  updatedAt: Date;
}

export interface PersonTraitRow {
  id: string;
  createdById: string;
  personId: string;
  traitId: string;
  value: number | null;
  rank: number | null;
  specialisation: string | null;
  startedAt: Date | null;
  expiresAt: Date | null;
  sourcePersonId: string | null;
  sourceItemInstanceId: string | null;
  targetLocationId: string | null;
  notes: string | null;
  createdAt: Date;
  updatedAt: Date;
}

type Where = Record<string, unknown>;

/** The part of the app's Prisma client the store uses (its schema carries prisma/vtt.prisma). */
export interface TraitsPrisma {
  vttTrait: {
    findMany(args: { where?: Where; orderBy?: unknown; skip?: number; take?: number }): Promise<TraitRow[]>;
    findUnique(args: { where: { id: string } }): Promise<TraitRow | null>;
    count(args: { where?: Where }): Promise<number>;
    createMany(args: { data: Record<string, unknown>[] }): Promise<unknown>;
  };
  vttPersonTrait: {
    findMany(args: { where?: Where; orderBy?: unknown; skip?: number; take?: number }): Promise<PersonTraitRow[]>;
    findUnique(args: { where: { id: string } }): Promise<PersonTraitRow | null>;
    count(args: { where?: Where }): Promise<number>;
    create(args: { data: Record<string, unknown> }): Promise<PersonTraitRow>;
    update(args: { where: { id: string }; data: Record<string, unknown> }): Promise<PersonTraitRow>;
    delete(args: { where: { id: string } }): Promise<PersonTraitRow>;
  };
}

/** Seed each template pack's templates that aren't there yet; returns how many were written. */
export async function seedTemplates(prisma: TraitsPrisma, packs: ReadonlyMap<string, TemplatePack>): Promise<number> {
  let written = 0;
  for (const slug of TEMPLATE_PACKS) {
    const pack = packs.get(slug);
    if (pack === undefined) continue;
    const present = new Set(
      (await prisma.vttTrait.findMany({ where: { gameSystemId: slug, campaignId: null } })).map(
        (one) => `${one.kind ?? ''}/${one.slug ?? ''}`,
      ),
    );
    const data = templatesOf(pack)
      .filter((one) => !present.has(`${one.kind}/${one.slug}`))
      .map((one) => ({ ...one, gameSystemId: slug, campaignId: null, createdById: SYSTEM_OWNER }));
    if (data.length > 0) {
      await prisma.vttTrait.createMany({ data });
      written += data.length;
    }
  }
  return written;
}

const iso = (when: Date | null): string | null => (when === null ? null : when.toISOString());

/** A trait in the server's shape (rpg_traits TraitModel). */
export function traitOut(row: TraitRow): Record<string, unknown> {
  return {
    id: row.id,
    name: row.name,
    description: row.description,
    kind: row.kind,
    slug: row.slug,
    game_system_id: row.gameSystemId,
    campaign_id: row.campaignId,
    default_duration_seconds: row.defaultDurationSeconds,
    created_at: iso(row.createdAt),
    updated_at: iso(row.updatedAt),
  };
}

/** A person_trait in the server's shape (rpg_traits PersonTraitModel). */
export function personTraitOut(row: PersonTraitRow): Record<string, unknown> {
  return {
    id: row.id,
    person_id: row.personId,
    trait_id: row.traitId,
    value: row.value,
    rank: row.rank,
    specialisation: row.specialisation,
    started_at: iso(row.startedAt),
    expires_at: iso(row.expiresAt),
    source_person_id: row.sourcePersonId,
    source_item_instance_id: row.sourceItemInstanceId,
    target_location_id: row.targetLocationId,
    notes: row.notes,
    created_at: iso(row.createdAt),
    updated_at: iso(row.updatedAt),
  };
}

/** A person_trait body's fields, as the store's columns: the ones given, checked; or a problem. */
export function personTraitFields(given: Record<string, unknown>, creating: boolean): Record<string, unknown> | string {
  const out: Record<string, unknown> = {};
  const text = {
    person_id: 'personId',
    trait_id: 'traitId',
    specialisation: 'specialisation',
    source_person_id: 'sourcePersonId',
    source_item_instance_id: 'sourceItemInstanceId',
    target_location_id: 'targetLocationId',
    notes: 'notes',
  } as const;
  const keys = creating ? Object.keys(text) : Object.keys(text).filter((key) => key !== 'person_id' && key !== 'trait_id');
  for (const key of keys) {
    if (!(key in given)) continue;
    const value = given[key];
    if (value !== null && typeof value !== 'string') return `${key} is text`;
    out[text[key as keyof typeof text]] = value;
  }
  if (typeof given.specialisation === 'string' && given.specialisation.length > 100)
    return 'specialisation is at most 100 characters';
  for (const key of ['value', 'rank'] as const) {
    if (!(key in given)) continue;
    const value = given[key];
    if (value !== null && (typeof value !== 'number' || !Number.isFinite(value))) return `${key} is a number`;
    if (key === 'rank' && typeof value === 'number' && !Number.isInteger(value)) return 'rank is a whole number';
    out[key] = value;
  }
  for (const [key, column] of [
    ['started_at', 'startedAt'],
    ['expires_at', 'expiresAt'],
  ] as const) {
    if (!(key in given)) continue;
    const value = given[key];
    if (value === null) out[column] = null;
    else if (typeof value === 'string' && !Number.isNaN(Date.parse(value))) out[column] = new Date(value);
    else return `${key} is a date and time`;
  }
  if (creating && (typeof out.personId !== 'string' || !out.personId || typeof out.traitId !== 'string' || !out.traitId)) {
    return 'A person_trait needs a person_id and a trait_id';
  }
  return out;
}

export interface SheetEntry {
  trait_id: string;
  slug: string | null;
  name: string;
  kind: string | null;
  value: number | null;
  rank: number | null;
  specialisation: string | null;
}

export interface SheetSections {
  characteristics: SheetEntry[];
  skills: SheetEntry[];
  resources: SheetEntry[];
  origins: SheetEntry[];
  abilities: SheetEntry[];
}

const CHARACTERISTICS = new Set(['characteristic', 'attribute']);
const ORIGINS = new Set([
  'homeworld',
  'background',
  'role',
  'elite-advance',
  'divination',
  'origin',
  'class',
  'subclass',
  'species',
]);

/** Which section of the sheet a trait's kind goes in (rpg_dice's sheet_for). */
export function sectionOf(kind: string | null): keyof SheetSections {
  const found = kind ?? '';
  if (CHARACTERISTICS.has(found)) return 'characteristics';
  if (found === 'skill' || found === 'save') return 'skills';
  if (found === 'resource') return 'resources';
  if (ORIGINS.has(found)) return 'origins';
  return 'abilities';
}

/** A character's live traits (no end, or one still ahead), as rpg_dice's sheet sorts them. */
export async function sheetSections(prisma: TraitsPrisma, personId: string, now: Date = new Date()): Promise<SheetSections> {
  const sections: SheetSections = { characteristics: [], skills: [], resources: [], origins: [], abilities: [] };
  const rows = await prisma.vttPersonTrait.findMany({ where: { personId } });
  const traits = new Map<string, TraitRow | null>();
  for (const row of rows) {
    if (row.expiresAt !== null && row.expiresAt.getTime() <= now.getTime()) continue;
    if (!traits.has(row.traitId)) traits.set(row.traitId, await prisma.vttTrait.findUnique({ where: { id: row.traitId } }));
    const trait = traits.get(row.traitId);
    if (trait == null) continue;
    sections[sectionOf(trait.kind)].push({
      trait_id: trait.id,
      slug: trait.slug,
      name: trait.name,
      kind: trait.kind,
      value: row.value,
      rank: row.rank,
      specialisation: row.specialisation,
    });
  }
  // The server's order: by name, then specialisation, case-folded, by code point (Python's sort).
  const fold = (text: string | null): string => (text ?? '').toLowerCase();
  const order = (a: string, b: string): number => (a < b ? -1 : a > b ? 1 : 0);
  for (const entries of Object.values(sections) as SheetEntry[][]) {
    entries.sort((a, b) => order(fold(a.name), fold(b.name)) || order(fold(a.specialisation), fold(b.specialisation)));
  }
  return sections;
}
