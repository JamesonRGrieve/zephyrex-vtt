// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The lite traits store (the operator, 2026-12-08, qq #92): the srd-5e pack's templates seeded once, as
 * the server's rpg_traits migrations 005-008 seed them; trait and person_trait routes in the server's
 * shapes, for people the wiki shows the caller; and the sheet reading a character's traits. The app's
 * Prisma client is stood in for by an in-memory one with the calls the store makes.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import srd5e from '../packs/srd-5e.json';
import { vttLite } from './lite';
import {
  sectionOf,
  seedTemplates,
  templatesOf,
  type PersonTraitRow,
  type TemplatePack,
  type TraitRow,
  type TraitsPrisma,
} from './liteTraits';

type Row = Record<string, unknown> & { id: string };

/** An in-memory table answering the Prisma calls the store makes (equality filters, skip and take). */
function table<T extends Row>(defaults: () => Partial<T>) {
  const rows: T[] = [];
  let next = 0;
  const matches = (row: T, where: Record<string, unknown> = {}): boolean =>
    Object.entries(where).every(([key, value]) => (row[key] ?? null) === value);
  return {
    rows,
    findMany: async ({ where, skip = 0, take }: { where?: Record<string, unknown>; skip?: number; take?: number }) => {
      const found = rows.filter((row) => matches(row, where));
      return found.slice(skip, take === undefined ? undefined : skip + take);
    },
    findUnique: async ({ where }: { where: { id: string } }) => rows.find((row) => row.id === where.id) ?? null,
    count: async ({ where }: { where?: Record<string, unknown> }) => rows.filter((row) => matches(row, where)).length,
    create: async ({ data }: { data: Record<string, unknown> }) => {
      const now = new Date();
      const row = { ...defaults(), id: `r${++next}`, createdAt: now, updatedAt: now, ...data } as unknown as T;
      rows.push(row);
      return row;
    },
    createMany: async ({ data }: { data: Record<string, unknown>[] }) => {
      for (const one of data) {
        const now = new Date();
        rows.push({ ...defaults(), id: `t${++next}`, createdAt: now, updatedAt: now, ...one } as unknown as T);
      }
      return { count: data.length };
    },
    update: async ({ where, data }: { where: { id: string }; data: Record<string, unknown> }) => {
      const row = rows.find((one) => one.id === where.id)!;
      Object.assign(row, data, { updatedAt: new Date() });
      return row;
    },
    delete: async ({ where }: { where: { id: string } }) => {
      const at = rows.findIndex((one) => one.id === where.id);
      return rows.splice(at, 1)[0]!;
    },
  };
}

function store() {
  const traits = table<TraitRow & Row>(() => ({
    description: null,
    kind: null,
    slug: null,
    gameSystemId: null,
    campaignId: null,
    defaultDurationSeconds: null,
  }));
  const held = table<PersonTraitRow & Row>(() => ({
    value: null,
    rank: null,
    specialisation: null,
    startedAt: null,
    expiresAt: null,
    sourcePersonId: null,
    sourceItemInstanceId: null,
    targetLocationId: null,
    notes: null,
  }));
  const prisma = { vttTrait: traits, vttPersonTrait: held } as unknown as TraitsPrisma;
  return { prisma, traits, held };
}

/** The wiki's lite API: Corin (in a srd-5e campaign) is readable; anyone else is not. */
function wiki(): void {
  const answers: Record<string, unknown> = {
    '/api/v1/person/corin': {
      person: { id: 'corin', name: 'Corin Ashvale', campaign_id: 'c1', description: 'Cantrips: Fire Bolt, Message.' },
    },
    '/api/v1/campaign/c1': { campaign: { id: 'c1', game_system_id: 'srd-5e' } },
    '/api/v1/item_instance': { item_instances: [], pagination: { has_more: false } },
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: URL) => {
      const found = answers[url.pathname];
      return found === undefined ? new Response('{}', { status: 404 }) : Response.json(found);
    }),
  );
}

const at = (path: string, init: RequestInit = {}): Request =>
  new Request(`http://table.local/api/v1/${path}`, { headers: { cookie: 'session=1' }, ...init });
const send = (path: string, method: string, body: unknown): Request =>
  at(path, { method, body: JSON.stringify(body), headers: { cookie: 'session=1', 'content-type': 'application/json' } });
const params = (id: string) => ({ params: Promise.resolve({ id }) });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the lite traits store', () => {
  it("derives the srd-5e pack's templates as the server's migrations 005-008 do, and seeds them once", async () => {
    const pack = srd5e as unknown as TemplatePack;
    const found = templatesOf(pack);
    const count = (kind: string) => found.filter((one) => one.kind === kind).length;
    expect([count('characteristic'), count('skill'), count('resource'), count('save')]).toEqual([6, 18, 4, 6]);
    expect(count('weapon')).toBe(pack.weapons!.length);
    expect(found.find((one) => one.slug === 'stealth')).toEqual({
      kind: 'skill',
      slug: 'stealth',
      name: 'Stealth',
      description: 'Governed by Dexterity. System Reference Document 5.2, Playing the Game › D20 Tests › Skills.',
    });
    expect(found.find((one) => one.slug === 'dexterity-save')?.name).toBe('Dexterity Saving Throw');

    const { prisma, traits } = store();
    const packs = new Map([['srd-5e', pack]]);
    expect(await seedTemplates(prisma, packs)).toBe(found.length);
    expect(await seedTemplates(prisma, packs)).toBe(0);
    expect(
      traits.rows.every((one) => one.gameSystemId === 'srd-5e' && one.campaignId === null && one.createdById === 'SYSTEM'),
    ).toBe(true);
  });

  it("gives a character traits through the routes, and the sheet reads them as the server's does", async () => {
    wiki();
    const { prisma, held } = store();
    const lite = vttLite({ prisma, ownerOf: () => 'owner-1' });
    const template = async (slug: string): Promise<string> => {
      const answer = (await (
        await lite.traits.GET(at(`trait?slug=${slug}&game_system_id=srd-5e&campaign_id=null`))
      ).json()) as {
        traits: { id: string; kind: string }[];
      };
      expect(answer.traits).toHaveLength(1);
      return answer.traits[0]!.id;
    };
    const give = async (body: Record<string, unknown>): Promise<Response> =>
      lite.personTraits.POST(send('person_trait', 'POST', { person_trait: body }));

    const dex = await give({ person_id: 'corin', trait_id: await template('dexterity'), value: 14 });
    expect(dex.status).toBe(201);
    const made = ((await dex.json()) as { person_trait: { id: string; person_id: string; value: number } }).person_trait;
    expect([made.person_id, made.value]).toEqual(['corin', 14]);
    expect(held.rows[0]!.createdById).toBe('owner-1');
    expect((await give({ person_id: 'corin', trait_id: await template('intelligence'), value: 16 })).status).toBe(201);
    expect((await give({ person_id: 'corin', trait_id: await template('stealth'), rank: 1 })).status).toBe(201);
    expect((await give({ person_id: 'corin', trait_id: await template('intelligence-save'), rank: 1 })).status).toBe(201);
    expect((await give({ person_id: 'corin', trait_id: await template('hit-points'), value: 8 })).status).toBe(201);
    const blessed = await give({
      person_id: 'corin',
      trait_id: await template('charisma'),
      value: 18,
      expires_at: '2020-01-01T00:00:00Z',
    });
    expect(blessed.status).toBe(201);

    expect((await give({ person_id: 'stranger', trait_id: await template('dexterity'), value: 10 })).status).toBe(404);
    expect((await give({ person_id: 'corin', trait_id: 'nothing', value: 10 })).status).toBe(404);
    expect((await give({ person_id: 'corin', trait_id: await template('dexterity'), value: 'high' })).status).toBe(422);
    expect((await give({ person_id: 'corin' })).status).toBe(422);

    const sheet = (await (
      await lite.diceSheet.POST(send('dice/sheet', 'POST', { sheet: { person_id: 'corin' } }))
    ).json()) as { sheet: Record<string, { name: string; value: number | null; rank: number | null }[] | boolean | string> };
    const names = (key: string) => (sheet.sheet[key] as { name: string }[]).map((one) => one.name);
    expect(sheet.sheet.has_sheet).toBe(true);
    expect(sheet.sheet.system).toBe('srd-5e');
    expect(names('characteristics')).toEqual(['Dexterity', 'Intelligence']);
    expect(names('skills')).toEqual(['Intelligence Saving Throw', 'Stealth']);
    expect(names('resources')).toEqual(['Hit Points']);
    expect(names('abilities')).toEqual(['Fire Bolt', 'Message']);

    const listed = (await (await lite.personTraits.GET(at('person_trait?person_id=corin'))).json()) as {
      person_traits: { id: string }[];
      pagination: { total: number };
    };
    expect(listed.pagination.total).toBe(6);
    expect((await lite.personTraits.GET(at('person_trait?person_id=stranger'))).status).toBe(404);

    const changed = await lite.personTrait.PUT(
      send(`person_trait/${made.id}`, 'PUT', { person_trait: { value: 15 } }),
      params(made.id),
    );
    expect(((await changed.json()) as { person_trait: { value: number } }).person_trait.value).toBe(15);
    expect(held.rows.find((one) => one.id === made.id)?.updatedById).toBe('owner-1');
    expect(
      (await lite.personTrait.DELETE(at(`person_trait/${made.id}`, { method: 'DELETE' }), params(made.id))).status,
    ).toBe(204);
    expect((await lite.personTrait.GET(at(`person_trait/${made.id}`), params(made.id))).status).toBe(404);
  });

  it("answers an app's refusal of the writer (ownerOf throwing a status) with that status, before any write", async () => {
    wiki();
    const { prisma, held } = store();
    const refused = Object.assign(new Error('Cross-site write refused'), { status: 403 });
    const lite = vttLite({
      prisma,
      ownerOf: () => {
        throw refused;
      },
    });
    const id = ((await (await lite.traits.GET(at('trait?slug=dexterity'))).json()) as { traits: { id: string }[] })
      .traits[0]!.id;
    const post = await lite.personTraits.POST(
      send('person_trait', 'POST', { person_trait: { person_id: 'corin', trait_id: id, value: 12 } }),
    );
    expect(post.status).toBe(403);
    const put = await lite.personTrait.PUT(send('person_trait/r1', 'PUT', { person_trait: { value: 9 } }), params('r1'));
    expect(put.status).toBe(403);
    expect(held.rows).toHaveLength(0);
  });

  it('answers 501 for the store without a Prisma client, and the sheet stays sheetless', async () => {
    wiki();
    const lite = vttLite();
    expect((await lite.traits.GET(at('trait'))).status).toBe(501);
    expect((await lite.personTraits.GET(at('person_trait?person_id=corin'))).status).toBe(501);
    const sheet = (await (
      await lite.diceSheet.POST(send('dice/sheet', 'POST', { sheet: { person_id: 'corin' } }))
    ).json()) as {
      sheet: { has_sheet: boolean; abilities: { name: string }[] };
    };
    expect([sheet.sheet.has_sheet, sheet.sheet.abilities.map((one) => one.name)]).toEqual([false, ['Fire Bolt', 'Message']]);
  });

  it("sorts a trait's kind into the sheet's sections as rpg_dice does", () => {
    expect(['attribute', 'characteristic', 'skill', 'save', 'resource', 'class', 'spell', null].map(sectionOf)).toEqual([
      'characteristics',
      'characteristics',
      'skills',
      'skills',
      'resources',
      'origins',
      'abilities',
      'abilities',
    ]);
  });
});
