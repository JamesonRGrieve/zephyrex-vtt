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
 *   campaign's game_system_id; gear is what the person owns; lite has no trait store yet, so the
 *   abilities are the spells their note's "Cantrips: … Prepared: …" line names (kind "spell") and
 *   has_sheet is false (no characteristics).
 *
 * The app mounts each handler on its own route (app/api/v1/game_system/route.lite.ts …), so they sit
 * beside its other catch-alls.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { delimiter, join } from 'node:path';
// The open packs, imported so an app's bundler carries them into its server build (a path to the
// package's files would not survive a standalone build).
import srd5e from '../packs/srd-5e.json';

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
  /** The app's Prisma client: unused for now (lite's VTT records are read through the wiki). */
  prisma?: unknown;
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

export function vttLite({ packsDirs = [] }: VttLiteOptions = {}) {
  // The open packs first, then a private table's own: the first with a slug wins, as the server's.
  const packs = (): Map<string, Pack> => {
    const found = new Map(OPEN_PACKS);
    for (const [slug, pack] of readPacks([...envDirs(), ...packsDirs])) if (!found.has(slug)) found.set(slug, pack);
    return found;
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
    const person = record(await wiki(request, `person/${encodeURIComponent(personId)}`), 'person');
    if (person === null) return problem(404, 'Request searched PersonModel and could not find the required record.');
    const campaignId = typeof person.campaign_id === 'string' ? person.campaign_id : null;
    const campaign =
      campaignId === null ? null : record(await wiki(request, `campaign/${encodeURIComponent(campaignId)}`), 'campaign');
    const systemId = typeof campaign?.game_system_id === 'string' ? campaign.game_system_id : null;
    const system = systemId !== null && packs().has(systemId) ? systemId : null;
    // What they own, by its item's name (the server's reading without items_carried).
    const gear: Record<string, unknown>[] = [];
    const names = new Map<string, string | null>();
    for (let offset = 0; ;) {
      const page = await wiki(
        request,
        `item_instance?owner_person_id=${encodeURIComponent(personId)}&offset=${offset}&limit=200`,
      );
      const rows = (page?.item_instances as Record<string, unknown>[] | undefined) ?? [];
      for (const row of rows) {
        const itemId = typeof row.item_id === 'string' ? row.item_id : null;
        if (itemId !== null && !names.has(itemId)) {
          const item = record(await wiki(request, `item/${encodeURIComponent(itemId)}`), 'item');
          names.set(itemId, typeof item?.name === 'string' ? item.name : null);
        }
        gear.push({
          id: row.id,
          item_id: itemId,
          name: itemId === null ? null : (names.get(itemId) ?? null),
          quantity: Number(row.quantity ?? 1) || 1,
        });
      }
      const more = (page?.pagination as { has_more?: boolean } | undefined)?.has_more;
      if (!more || rows.length === 0) break;
      offset += rows.length;
    }
    const abilities = spellNames(typeof person.description === 'string' ? person.description : null).map((name) => ({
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
        has_sheet: false,
        characteristics: [],
        skills: [],
        resources: [],
        origins: [],
        abilities,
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
