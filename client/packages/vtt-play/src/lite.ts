// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The VTT's lite edition, for an app that composes it (rpg-ai lite; the operator, 2026-12-04: "build
 * the vttLite catch-all … serving game_system and dice/sheet with the real system"). Server-side only:
 * route handlers on the Web Request/Response, with no database of their own.
 *
 * - `game_system`: the game systems lite knows are its rules packs: the open ones this package ships
 *   (packs/, the server's rpg_systems packs, kept identical), then a private table's own, from each
 *   directory in VTT_PACKS_DIRS as the server reads them, each keyed by its slug, its id here ("srd-5e").
 * - `dice/sheet`: rpg_dice's character_sheet in the server's shape, read through the wiki's lite API
 *   (same origin, the caller's own credentials, so its access is the wiki's): the system is the
 *   campaign's game_system_id; gear is what the person owns; the rest is their traits from the
 *   traits store (liteTraits.ts, with the app's `prisma`), plus the spells their note's "Cantrips: …
 *   Prepared: …" line names that the store doesn't hold (kind "spell"); has_sheet when a
 *   characteristic has a value.
 * - `trait`, `person_trait`: the traits store's routes (liteTraits.ts); the srd-5e pack's templates
 *   are seeded on first use.
 * - `builder/options`, `ability-roll`, `abilities`, `choices`, `choose`: rpg_builder's creation steps
 *   over the store (liteBuilder.ts), for a person the wiki shows the caller, under their campaign's pack.
 *   Lite ships no classes, backgrounds or species (the operator, 2026-12-08, qq #138: "Leave it
 *   empty"): a campaign adds its own as traits of those kinds, and the choices offer them.
 * - `encounter`, `encounter/{id}/order|initiative|start|next|end|options|action|disposition`,
 *   `encounter/begin|current`, `combatant`: rpg_combat's turn order, weapon attacks and lasting hit
 *   points over the store (liteCombat.ts), for campaigns the wiki shows the caller.
 *
 * The app mounts each handler on its own route (app/api/v1/game_system/route.lite.ts …), so they sit
 * beside its other catch-alls.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { delimiter, join } from 'node:path';
// The open packs, imported so an app's bundler carries them into its server build (a path to the
// package's files would not survive a standalone build).
import srd5e from '../packs/srd-5e.json';
import {
  BuilderError,
  builderChoices,
  builderOptions,
  choose,
  rollAbilities,
  setAbilities,
  type BuilderPack,
  type BuilderSubject,
} from './liteBuilder';
import {
  LiteCombat,
  combatantOut,
  encounterOut,
  type CombatPack,
  type CombatPrisma,
  type CombatWorld,
  type Draw,
  type LitePrismaClient,
} from './liteCombat';
export type { LitePrismaClient, Draw } from './liteCombat';
import { personTraitFields, personTraitOut, seedTemplates, sheetSections, traitOut, type TemplatePack } from './liteTraits';

/**
 * The server-side extensions these routes serve, as server-framework lists its own (GET /v1/extension):
 * an app's own extension route lists them beside the wiki's (WIKI_LITE_EXTENSIONS). Only rpg_systems:
 * its game systems are served whole, so the wiki's vault_import sets a campaign's game_system_id from a
 * framing note's `system:`. rpg_dice isn't listed: it would turn on the dice tray and checks, which
 * lite doesn't serve; its one sheet route is called by name.
 */
export const VTT_LITE_EXTENSIONS = [
  {
    id: 'lite-rpg_systems',
    name: 'rpg_systems',
    friendly_name: 'Game systems',
    description: 'The rules packs a campaign is played under',
  },
] as const;

export interface VttLiteOptions {
  /** More directories of packs, after the open ones and VTT_PACKS_DIRS; none is usual. */
  packsDirs?: readonly string[];
  /** Who a request's writes belong to (the app's owner, e.g. @zephyrex/lite's localOwner(request).id); "local" by default. */
  ownerOf?: (request: Request) => string;
  /** The app's Prisma client, whose schema carries prisma/vtt.prisma (scripts/prisma-fragment.mjs): the
   * traits store (liteTraits.ts), the builder's kept rolls (liteBuilder.ts) and combat's encounters
   * (liteCombat.ts). Without it the sheet has no characteristics and the store's routes 501. */
  prisma?: LitePrismaClient;
  /** The dice combat rolls with (a die's sides → its face); the system's random source by default. Tests fix it. */
  draw?: Draw;
}

type Pack = Record<string, unknown> & { system: string };

/** The packs this package ships, by slug. */
const OPEN_PACKS: ReadonlyMap<string, Pack> = new Map([[srd5e.system, srd5e as unknown as Pack]]);

/** A private table's pack directories, as the server reads them (VTT_PACKS_DIRS, path-separated). */
const envDirs = (): string[] => (process.env.VTT_PACKS_DIRS ?? '').split(delimiter).filter(Boolean);
type Params = { params: Promise<Record<string, string | undefined>> };

/** Every pack in the directories, by its slug: the first directory with a slug wins, as the server's. */
export function readPacks(dirs: readonly string[]): Map<string, Pack> {
  const found = new Map<string, Pack>();
  for (const dir of dirs) {
    let names: string[];
    try {
      names = readdirSync(dir)
        .filter((name) => name.endsWith('.json'))
        .sort();
    } catch {
      continue;
    }
    for (const name of names) {
      const slug = name.slice(0, -'.json'.length);
      if (found.has(slug) || !statSync(join(dir, name)).isFile()) continue;
      try {
        const pack = JSON.parse(readFileSync(join(dir, name), 'utf8')) as Pack;
        if (typeof pack.system === 'string' && pack.system === slug) found.set(slug, pack);
      } catch {
        // A pack that doesn't parse isn't a system; the rest still are.
      }
    }
  }
  return found;
}

/** A pack as a game system record, in the server's game_systems shape. */
function systemOf(slug: string, pack: Pack): Record<string, unknown> {
  const name = typeof pack.name === 'string' ? pack.name : typeof pack.source === 'string' ? pack.source : slug;
  return {
    id: slug,
    slug,
    name,
    description: typeof pack.license === 'string' ? `${name} (${pack.license})` : null,
    setting_id: null,
  };
}

const SPELL_LINES = /\b(Cantrips|Prepared)\s*:\s*([^.\n]+)/gi;

/** The spells a note's Cantrips: and Prepared: lines name, in order, once each (as rpg_builder reads them). */
export function spellNames(text: string | null | undefined): string[] {
  const found: string[] = [];
  for (const match of (text ?? '').matchAll(SPELL_LINES)) {
    for (const raw of (match[2] ?? '').split(',')) {
      const name = raw.trim();
      if (name && !found.some((one) => one.toLowerCase() === name.toLowerCase())) found.push(name);
    }
  }
  return found;
}

const slugOf = (name: string): string =>
  name
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');

function problem(status: number, message: string): Response {
  return Response.json({ detail: { message } }, { status });
}

/** The wiki's lite API, same origin, with the caller's credentials: its answer, or null on a 404 or 403. */
async function wiki(request: Request, path: string): Promise<Record<string, unknown> | null> {
  const headers = new Headers();
  for (const name of ['cookie', 'authorization']) {
    const value = request.headers.get(name);
    if (value !== null) headers.set(name, value);
  }
  const response = await fetch(new URL(`/api/v1/${path}`, request.url), { headers, cache: 'no-store' });
  if (response.status === 404 || response.status === 403) return null;
  if (!response.ok) throw new Error(`the wiki answered ${response.status} for ${path}`);
  return (await response.json()) as Record<string, unknown>;
}

const record = (body: Record<string, unknown> | null, key: string): Record<string, unknown> | null =>
  body !== null && typeof body[key] === 'object' && body[key] !== null ? (body[key] as Record<string, unknown>) : null;

export function vttLite({ packsDirs = [], prisma: client, ownerOf = () => 'local', draw }: VttLiteOptions = {}) {
  // The calls lite makes, on whatever client the app generated from the fragment.
  const prisma = client as unknown as CombatPrisma | undefined;
  // The open packs first, then a private table's own: the first with a slug wins, as the server's.
  const packs = (): Map<string, Pack> => {
    const found = new Map(OPEN_PACKS);
    for (const [slug, pack] of readPacks([...envDirs(), ...packsDirs])) if (!found.has(slug)) found.set(slug, pack);
    return found;
  };
  // The traits store, its templates seeded once per process (again after a failed seed).
  let seeded: Promise<unknown> | null = null;
  async function store(): Promise<CombatPrisma | null> {
    if (prisma === undefined) return null;
    seeded ??= seedTemplates(prisma, packs() as unknown as ReadonlyMap<string, TemplatePack>).catch((error: unknown) => {
      seeded = null;
      throw error;
    });
    await seeded;
    return prisma;
  }
  /** The person, when the wiki shows them to the caller; else null. */
  const personOf = async (request: Request, personId: string): Promise<Record<string, unknown> | null> =>
    record(await wiki(request, `person/${encodeURIComponent(personId)}`), 'person');
  const noStore = (): Response => problem(501, 'This app has no traits store: mount it as vttLite({ prisma })');
  const notFound = (model: string): Response =>
    problem(404, `Request searched ${model} and could not find the required record.`);
  const guarded =
    <A extends unknown[]>(handler: (...args: A) => Promise<Response>) =>
    async (...args: A): Promise<Response> => {
      try {
        return await handler(...args);
      } catch (error) {
        // An app's refusal (ownerOf's ApiError(403) for a cross-site write) and a builder's rule (422)
        // keep their own status.
        const status = (error as { status?: unknown } | null)?.status;
        const message = error instanceof Error ? error.message : String(error);
        return typeof status === 'number' && status >= 400 && status < 500
          ? problem(status, message)
          : problem(502, message);
      }
    };
  const paging = (request: Request): { offset: number; limit: number } => {
    const query = new URL(request.url).searchParams;
    const offset = Math.max(0, Number.parseInt(query.get('offset') ?? '0', 10) || 0);
    const limit = Math.min(1000, Math.max(1, Number.parseInt(query.get('limit') ?? '100', 10) || 100));
    return { offset, limit };
  };
  const bodyOf = async (request: Request, key: string): Promise<Record<string, unknown> | null> => {
    try {
      const body = (await request.json()) as Record<string, unknown> | null;
      const inner = body?.[key];
      return typeof inner === 'object' && inner !== null && !Array.isArray(inner)
        ? (inner as Record<string, unknown>)
        : null;
    } catch {
      return null;
    }
  };

  /** A person_trait whose person the wiki shows the caller, with the store; else the answer to give. */
  async function heldTrait(
    request: Request,
    id: string,
  ): Promise<Response | { traits: CombatPrisma; row: Awaited<ReturnType<CombatPrisma['vttPersonTrait']['create']>> }> {
    const traits = await store();
    if (traits === null) return noStore();
    const row = id ? await traits.vttPersonTrait.findUnique({ where: { id } }) : null;
    if (row === null || (await personOf(request, row.personId)) === null) return notFound('PersonTraitModel');
    return { traits, row };
  }

  /** The person's campaign and its game system's pack, as rpg_dice's _pack_for reads them. */
  async function campaignPack(
    request: Request,
    person: Record<string, unknown>,
  ): Promise<{ campaignId: string | null; system: string | null }> {
    const campaignId = typeof person.campaign_id === 'string' ? person.campaign_id : null;
    const campaign =
      campaignId === null ? null : record(await wiki(request, `campaign/${encodeURIComponent(campaignId)}`), 'campaign');
    const systemId = typeof campaign?.game_system_id === 'string' ? campaign.game_system_id : null;
    return { campaignId, system: systemId !== null && packs().has(systemId) ? systemId : null };
  }

  /**
   * A builder route: the body's envelope `key` with a person_id the wiki shows the caller, under their
   * campaign's pack, and the store; else the answer to give (the server's 422s and 404s).
   */
  function builderRoute(
    key: string,
    work: (
      store: CombatPrisma,
      subject: BuilderSubject,
      given: Record<string, unknown>,
      request: Request,
    ) => Promise<unknown>,
    write = false,
  ) {
    return guarded(async (request: Request): Promise<Response> => {
      if (write) ownerOf(request);
      const traits = await store();
      if (traits === null) return noStore();
      const given = await bodyOf(request, key);
      const personId = typeof given?.person_id === 'string' && given.person_id ? given.person_id : null;
      if (given === null || personId === null) return problem(422, `A ${key} object with a person_id is required`);
      const person = await personOf(request, personId);
      if (person === null) return notFound('PersonModel');
      const { campaignId, system } = await campaignPack(request, person);
      if (system === null) return problem(422, "This campaign's game system has no rules pack yet; use a check instead");
      const pack = packs().get(system) as unknown as BuilderPack;
      return Response.json(await work(traits, { personId, campaignId, pack }, given, request));
    });
  }

  /** What a person owns, by its item's name (and base name, a story weapon's SRD base). */
  async function gearOf(request: Request, personId: string) {
    const gear: { id: unknown; item_id: string | null; name: string | null; base_name: string | null; quantity: number }[] =
      [];
    const items = new Map<string, Record<string, unknown> | null>();
    for (let offset = 0; ;) {
      const page = await wiki(
        request,
        `item_instance?owner_person_id=${encodeURIComponent(personId)}&offset=${offset}&limit=200`,
      );
      const rows = (page?.item_instances as Record<string, unknown>[] | undefined) ?? [];
      for (const row of rows) {
        const itemId = typeof row.item_id === 'string' ? row.item_id : null;
        if (itemId !== null && !items.has(itemId))
          items.set(itemId, record(await wiki(request, `item/${encodeURIComponent(itemId)}`), 'item'));
        const item = itemId === null ? null : (items.get(itemId) ?? null);
        gear.push({
          id: row.id,
          item_id: itemId,
          name: typeof item?.name === 'string' ? item.name : null,
          base_name: typeof item?.base_name === 'string' ? item.base_name : null,
          quantity: Number(row.quantity ?? 1) || 1,
        });
      }
      const more = (page?.pagination as { has_more?: boolean } | undefined)?.has_more;
      if (!more || rows.length === 0) break;
      offset += rows.length;
    }
    return gear;
  }

  /** Combat as the caller, over the store, the wiki and the packs (liteCombat.ts). */
  function combatFor(request: Request, traits: CombatPrisma, owner: string): LiteCombat {
    const world: CombatWorld = {
      store: traits,
      owner,
      draw,
      person: async (personId) => {
        const found = personId ? await personOf(request, personId) : null;
        return found === null
          ? null
          : {
              id: String(found.id ?? personId),
              name: typeof found.name === 'string' ? found.name : null,
              kind: typeof found.kind === 'string' ? found.kind : null,
              campaign_id: typeof found.campaign_id === 'string' ? found.campaign_id : null,
            };
      },
      campaignShown: async (campaignId) =>
        campaignId !== '' && record(await wiki(request, `campaign/${encodeURIComponent(campaignId)}`), 'campaign') !== null,
      packOf: async (campaignId) => {
        const { system } = await campaignPack(request, { campaign_id: campaignId });
        return system === null ? null : (packs().get(system) as unknown as CombatPack);
      },
      carried: async (personId) =>
        (await gearOf(request, personId))
          .flatMap((one) => [one.name, one.base_name])
          .filter((name): name is string => !!name),
    };
    return new LiteCombat(world);
  }

  /** A combat route: the store, the body's envelope `key` (none for a GET), and the work's answer as JSON. */
  function combatRoute(
    key: string | null,
    work: (combat: LiteCombat, given: Record<string, unknown>, id: string, request: Request) => Promise<unknown>,
    status = 200,
  ) {
    return guarded(async (request: Request, context?: Params): Promise<Response> => {
      const write = !['GET', 'HEAD'].includes(request.method);
      const owner = write ? ownerOf(request) : 'local';
      const traits = await store();
      if (traits === null) return noStore();
      let given: Record<string, unknown> = {};
      if (key !== null) {
        const found = await bodyOf(request, key);
        if (found === null) return problem(422, `A ${key} object is required`);
        given = found;
      }
      const id = context === undefined ? '' : ((await context.params).id ?? '');
      return Response.json(await work(combatFor(request, traits, owner), given, id, request), { status });
    });
  }
  const text = (value: unknown): string | null => (typeof value === 'string' && value ? value : null);
  const strings = (value: unknown): string[] | null =>
    Array.isArray(value) && value.every((one) => typeof one === 'string') ? (value as string[]) : null;
  const needed = (value: string | null, what: string): string => {
    if (value === null) throw new BuilderError(`${what} is required`);
    return value;
  };

  async function sheet(request: Request): Promise<Response> {
    let body: unknown;
    try {
      body = await request.json();
    } catch {
      return problem(422, 'A sheet object with a person_id is required');
    }
    const asked = (body as { sheet?: { person_id?: unknown } } | null)?.sheet;
    const personId = typeof asked?.person_id === 'string' && asked.person_id ? asked.person_id : null;
    if (personId === null) return problem(422, 'A sheet object with a person_id is required');
    const person = await personOf(request, personId);
    if (person === null) return notFound('PersonModel');
    const { system } = await campaignPack(request, person);
    // What they own, by its item's name (the server's reading without items_carried).
    const gear = (await gearOf(request, personId)).map(({ id, item_id, name, quantity }) => ({
      id,
      item_id,
      name,
      quantity,
    }));
    const traits = await store();
    const sections =
      traits === null
        ? { characteristics: [], skills: [], resources: [], origins: [], abilities: [] }
        : await sheetSections(traits, personId);
    // The note's spells the store doesn't hold (a character built before it, or by hand).
    const held = new Set(sections.abilities.map((one) => one.slug));
    const noted = spellNames(typeof person.description === 'string' ? person.description : null)
      .filter((name) => !held.has(slugOf(name)))
      .map((name) => ({
        trait_id: `lite-spell:${slugOf(name)}`,
        slug: slugOf(name),
        name,
        kind: 'spell',
        value: null,
        rank: null,
        specialisation: null,
      }));
    return Response.json({
      sheet: {
        person_id: personId,
        name: typeof person.name === 'string' ? person.name : null,
        system,
        has_sheet: sections.characteristics.some((one) => one.value !== null),
        characteristics: sections.characteristics,
        skills: sections.skills,
        resources: sections.resources,
        origins: sections.origins,
        abilities: [...sections.abilities, ...noted],
        gear,
        state: null,
        inspiration: null,
      },
    });
  }

  return {
    /** GET /v1/game_system: the rules packs, by name. */
    gameSystems: {
      GET(): Response {
        const systems = [...packs()].map(([slug, pack]) => systemOf(slug, pack));
        systems.sort((a, b) => String(a.name).localeCompare(String(b.name)));
        return Response.json({
          game_systems: systems,
          pagination: { offset: 0, limit: systems.length, total: systems.length, has_more: false },
        });
      },
    },
    /** GET /v1/game_system/{id}: one pack's system, by slug. */
    gameSystem: {
      async GET(_request: Request, { params }: Params): Promise<Response> {
        const id = (await params).id ?? '';
        const pack = packs().get(id);
        return pack === undefined
          ? problem(404, 'Request searched GameSystemModel and could not find the required record.')
          : Response.json({ game_system: systemOf(id, pack) });
      },
    },
    /** GET /v1/trait: traits by slug, kind, game_system_id and campaign_id ("null" for templates), by name. */
    traits: {
      GET: guarded(async (request: Request): Promise<Response> => {
        const traits = await store();
        if (traits === null) return noStore();
        const query = new URL(request.url).searchParams;
        const where: Record<string, unknown> = {};
        for (const [key, column] of [
          ['slug', 'slug'],
          ['kind', 'kind'],
          ['game_system_id', 'gameSystemId'],
          ['campaign_id', 'campaignId'],
        ] as const) {
          const value = query.get(key);
          if (value !== null) where[column] = value === 'null' ? null : value;
        }
        const { offset, limit } = paging(request);
        const [rows, total] = await Promise.all([
          traits.vttTrait.findMany({ where, orderBy: [{ name: 'asc' }, { id: 'asc' }], skip: offset, take: limit }),
          traits.vttTrait.count({ where }),
        ]);
        return Response.json({
          traits: rows.map(traitOut),
          pagination: { offset, limit, total, has_more: offset + rows.length < total },
        });
      }),
    },
    /** GET /v1/person_trait?person_id=…: a character's traits; POST: give one (201). */
    personTraits: {
      GET: guarded(async (request: Request): Promise<Response> => {
        const traits = await store();
        if (traits === null) return noStore();
        const personId = new URL(request.url).searchParams.get('person_id');
        if (!personId) return problem(422, 'person_id is required');
        if ((await personOf(request, personId)) === null) return notFound('PersonModel');
        const { offset, limit } = paging(request);
        const where = { personId };
        const [rows, total] = await Promise.all([
          traits.vttPersonTrait.findMany({
            where,
            orderBy: [{ createdAt: 'asc' }, { id: 'asc' }],
            skip: offset,
            take: limit,
          }),
          traits.vttPersonTrait.count({ where }),
        ]);
        return Response.json({
          person_traits: rows.map(personTraitOut),
          pagination: { offset, limit, total, has_more: offset + rows.length < total },
        });
      }),
      POST: guarded(async (request: Request): Promise<Response> => {
        const traits = await store();
        if (traits === null) return noStore();
        const owner = ownerOf(request);
        const given = await bodyOf(request, 'person_trait');
        if (given === null) return problem(422, 'A person_trait object is required');
        const fields = personTraitFields(given, true);
        if (typeof fields === 'string') return problem(422, fields);
        if ((await personOf(request, String(fields.personId))) === null) return notFound('PersonModel');
        if ((await traits.vttTrait.findUnique({ where: { id: String(fields.traitId) } })) === null)
          return notFound('TraitModel');
        const created = await traits.vttPersonTrait.create({ data: { ...fields, createdById: owner } });
        return Response.json({ person_trait: personTraitOut(created) }, { status: 201 });
      }),
    },
    /** GET, PUT, DELETE /v1/person_trait/{id}: one of a character's traits (its person the wiki shows the caller). */
    personTrait: {
      GET: guarded(async (request: Request, { params }: Params): Promise<Response> => {
        const found = await heldTrait(request, (await params).id ?? '');
        return found instanceof Response ? found : Response.json({ person_trait: personTraitOut(found.row) });
      }),
      PUT: guarded(async (request: Request, { params }: Params): Promise<Response> => {
        const owner = ownerOf(request);
        const found = await heldTrait(request, (await params).id ?? '');
        if (found instanceof Response) return found;
        const given = await bodyOf(request, 'person_trait');
        if (given === null) return problem(422, 'A person_trait object is required');
        const fields = personTraitFields(given, false);
        if (typeof fields === 'string') return problem(422, fields);
        const updated = await found.traits.vttPersonTrait.update({
          where: { id: found.row.id },
          data: { ...fields, updatedById: owner },
        });
        return Response.json({ person_trait: personTraitOut(updated) });
      }),
      DELETE: guarded(async (request: Request, { params }: Params): Promise<Response> => {
        const found = await heldTrait(request, (await params).id ?? '');
        if (found instanceof Response) return found;
        await found.traits.vttPersonTrait.delete({ where: { id: found.row.id } });
        return new Response(null, { status: 204 });
      }),
    },
    /** POST /v1/builder/options: the ability score methods, the scores and any kept roll (liteBuilder.ts). */
    builderOptions: {
      POST: builderRoute('options', async (traits, subject) => ({ builder: await builderOptions(traits, subject) })),
    },
    /** POST /v1/builder/ability-roll: the pack's random generation, rolled here and kept. */
    builderAbilityRoll: {
      POST: builderRoute(
        'roll',
        async (traits, subject, given, request) => rollAbilities(traits, subject, given.again === true, ownerOf(request)),
        true,
      ),
    },
    /** POST /v1/builder/abilities: set the scores by a method, checked against it. */
    builderAbilities: {
      POST: builderRoute(
        'abilities',
        async (traits, subject, given, request) => {
          const scores = given.scores;
          if (typeof given.method !== 'string' || typeof scores !== 'object' || scores === null || Array.isArray(scores))
            throw new BuilderError('An abilities object needs a method and a score per ability slug');
          if (Object.values(scores).some((value) => !Number.isInteger(value)))
            throw new BuilderError('Each score is a whole number');
          const builder = await setAbilities(
            traits,
            subject,
            given.method,
            scores as Record<string, number>,
            ownerOf(request),
          );
          return { builder };
        },
        true,
      ),
    },
    /** POST /v1/builder/choices: the pack's creation steps, each choice's options and what's chosen. */
    builderChoices: {
      POST: builderRoute('choices', async (traits, subject) => ({ builder: await builderChoices(traits, subject) })),
    },
    /** POST /v1/builder/choose: record a creation choice (srd-5e: a class, background or species). */
    builderChoose: {
      POST: builderRoute(
        'choose',
        async (traits, subject, given, request) => {
          if (typeof given.kind !== 'string' || typeof given.trait_id !== 'string')
            throw new BuilderError('A choose object needs a kind and a trait_id');
          return { builder: await choose(traits, subject, given.kind, given.trait_id, ownerOf(request)) };
        },
        true,
      ),
    },
    /** GET /v1/encounter?campaign_id=: a campaign's encounters; POST: a new one (liteCombat.ts). */
    encounters: {
      GET: combatRoute(null, async (combat, _given, _id, request) => {
        const campaignId = new URL(request.url).searchParams.get('campaign_id') ?? '';
        if (!campaignId) throw new BuilderError('campaign_id is required');
        const { offset, limit } = paging(request);
        const rows = await combat.encounters(campaignId);
        return {
          encounters: rows.slice(offset, offset + limit).map(encounterOut),
          pagination: { offset, limit, total: rows.length, has_more: offset + limit < rows.length },
        };
      }),
      POST: combatRoute(
        'encounter',
        async (combat, given) => ({
          encounter: encounterOut(
            await combat.create({
              campaign_id: needed(text(given.campaign_id), 'campaign_id'),
              scene_id: text(given.scene_id),
              name: text(given.name),
            }),
          ),
        }),
        201,
      ),
    },
    /** GET /v1/encounter/{id}: one encounter. */
    encounter: {
      GET: combatRoute(null, async (combat, _given, id) => ({ encounter: encounterOut(await combat.encounter(id)) })),
    },
    /** POST /v1/encounter/begin: start_encounter (its combatants, stances, initiative and round 1). */
    encounterBegin: {
      POST: combatRoute('begin', async (combat, given) => {
        const dispositions = given.dispositions;
        if (dispositions !== undefined && (typeof dispositions !== 'object' || dispositions === null))
          throw new BuilderError('dispositions is an object by person id');
        return {
          encounter: await combat.begin({
            campaign_id: needed(text(given.campaign_id), 'campaign_id'),
            person_ids: strings(given.person_ids) ?? [],
            name: text(given.name),
            hidden_person_ids: strings(given.hidden_person_ids) ?? [],
            dispositions: (dispositions ?? {}) as Record<string, { disposition?: string | null; hostile_to?: string[] }>,
          }),
        };
      }),
    },
    /** GET /v1/encounter/{id}/order: the encounter in initiative order. */
    encounterOrder: {
      GET: combatRoute(null, async (combat, _given, id) => ({ encounter: await combat.order(id) })),
    },
    /** POST /v1/encounter/{id}/initiative: roll initiative under the pack (`reroll` for everyone). */
    encounterInitiative: {
      POST: combatRoute('roll', async (combat, given, id) => ({
        encounter: await combat.rollInitiative(id, given.reroll === true),
      })),
    },
    /** POST /v1/encounter/{id}/start: round 1, the first in the order to act. */
    encounterStart: {
      POST: combatRoute('control', async (combat, _given, id) => ({ encounter: await combat.start(id) })),
    },
    /** POST /v1/encounter/{id}/next: pass the turn; a new round after the last. */
    encounterNext: {
      POST: combatRoute('control', async (combat, _given, id) => ({ encounter: await combat.next(id) })),
    },
    /** POST /v1/encounter/{id}/end: end the fight. */
    encounterEnd: {
      POST: combatRoute('control', async (combat, _given, id) => ({ encounter: await combat.end(id) })),
    },
    /** POST /v1/encounter/current: a campaign's fight in progress, or none. */
    encounterCurrent: {
      POST: combatRoute('current', async (combat, given) => ({
        encounter: await combat.current(needed(text(given.campaign_id), 'campaign_id')),
      })),
    },
    /** POST /v1/encounter/{id}/options: a combatant's legal choices now. */
    encounterOptions: {
      POST: combatRoute('combat_options', async (combat, given, id) => ({
        combat_options: await combat.options(id, needed(text(given.person_id), 'person_id')),
      })),
    },
    /** POST /v1/encounter/{id}/action: take one of the options' attacks, resolved by the pack's rules. */
    encounterAction: {
      POST: combatRoute('combat_action', async (combat, given, id) => ({
        combat_action: await combat.act(id, {
          person_id: needed(text(given.person_id), 'person_id'),
          action_id: needed(text(given.action_id), 'action_id'),
          target_ids: strings(given.target_ids) ?? [],
          use_reaction: given.use_reaction === true,
          slot_level: typeof given.slot_level === 'number' ? given.slot_level : null,
        }),
      })),
    },
    /** POST /v1/encounter/{id}/disposition: set_disposition (a combatant's stance and hostility). */
    encounterDisposition: {
      POST: combatRoute('disposition', async (combat, given, id) => ({
        encounter: await combat.setDisposition(
          id,
          needed(text(given.person_id), 'person_id'),
          text(given.disposition),
          given.hostile_to === undefined ? null : (strings(given.hostile_to) ?? []),
        ),
      })),
    },
    /** GET /v1/combatant?encounter_id=: an encounter's combatants; POST: add one. */
    combatants: {
      GET: combatRoute(null, async (combat, _given, _id, request) => {
        const rows = await combat.combatants(new URL(request.url).searchParams.get('encounter_id') ?? '');
        return {
          combatants: rows.map(combatantOut),
          pagination: { offset: 0, limit: rows.length, total: rows.length, has_more: false },
        };
      }),
      POST: combatRoute(
        'combatant',
        async (combat, given) => ({
          combatant: combatantOut(
            await combat.addCombatant({
              encounter_id: needed(text(given.encounter_id), 'encounter_id'),
              person_id: text(given.person_id),
              name: text(given.name),
              initiative: typeof given.initiative === 'number' ? given.initiative : null,
              is_hidden: given.is_hidden === true,
            }),
          ),
        }),
        201,
      ),
    },
    /** PUT, DELETE /v1/combatant/{id}: change a combatant (name, initiative, defeated, hidden), or take it out. */
    combatant: {
      PUT: combatRoute('combatant', async (combat, given, id) => {
        const change: { name?: string | null; initiative?: number | null; is_defeated?: boolean; is_hidden?: boolean } = {};
        if ('name' in given) change.name = text(given.name);
        if ('initiative' in given) {
          if (given.initiative !== null && typeof given.initiative !== 'number')
            throw new BuilderError('initiative is a number');
          change.initiative = given.initiative as number | null;
        }
        if (typeof given.is_defeated === 'boolean') change.is_defeated = given.is_defeated;
        if (typeof given.is_hidden === 'boolean') change.is_hidden = given.is_hidden;
        return { combatant: combatantOut(await combat.setCombatant(id, change)) };
      }),
      DELETE: guarded(async (request: Request, { params }: Params): Promise<Response> => {
        ownerOf(request);
        const traits = await store();
        if (traits === null) return noStore();
        await combatFor(request, traits, 'local').removeCombatant((await params).id ?? '');
        return new Response(null, { status: 204 });
      }),
    },
    /** POST /v1/dice/sheet: a character's sheet, as the server's rpg_dice character_sheet answers it. */
    diceSheet: {
      async POST(request: Request): Promise<Response> {
        try {
          return await sheet(request);
        } catch (error) {
          return problem(502, error instanceof Error ? error.message : String(error));
        }
      },
    },
  };
}
