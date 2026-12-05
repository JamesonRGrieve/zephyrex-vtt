// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-or-later
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { readPacks, spellNames, VTT_LITE_EXTENSIONS, vttLite } from './lite';

function packsDir(): string {
  const open = mkdtempSync(join(tmpdir(), 'vtt-packs-'));
  writeFileSync(
    join(open, 'srd-5e.json'),
    JSON.stringify({ system: 'srd-5e', source: 'System Reference Document 5.2', license: 'CC-BY-4.0' }),
  );
  writeFileSync(join(open, 'broken.json'), '{ not json');
  return open;
}

/** The wiki's lite API, as the sheet reads it: a person, their campaign, what they own. */
function wikiAnswers(campaign: Record<string, unknown>): void {
  const answers: Record<string, unknown> = {
    '/api/v1/person/corin': {
      person: {
        id: 'corin',
        name: 'Corin Ashvale',
        campaign_id: 'c1',
        description: 'Level 1 Human Wizard, Sage background (SRD 5.2.1). Cantrips: Fire Bolt, Message. Prepared: Shield.',
      },
    },
    '/api/v1/campaign/c1': { campaign },
    '/api/v1/item_instance': {
      item_instances: [{ id: 'i1', item_id: 'staff', quantity: 1 }],
      pagination: { has_more: false },
    },
    '/api/v1/item/staff': { item: { id: 'staff', name: 'Quarterstaff' } },
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: URL) => {
      const found = answers[url.pathname];
      return found === undefined ? new Response('{}', { status: 404 }) : Response.json(found);
    }),
  );
}

const ask = (body: unknown): Request =>
  new Request('http://table.local/api/v1/dice/sheet', {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { cookie: 'session=1' },
  });

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe('the VTT lite edition', () => {
  it("ships the open packs, so an app passes no path, and adds a private table's from VTT_PACKS_DIRS", async () => {
    const own = mkdtempSync(join(tmpdir(), 'vtt-private-'));
    writeFileSync(join(own, 'dh2.json'), JSON.stringify({ system: 'dh2', name: 'Dark Heresy 2e' }));
    expect(
      (await (vttLite().gameSystems.GET().json() as Promise<{ game_systems: { id: string }[] }>)).game_systems.map(
        (one) => one.id,
      ),
    ).toEqual(['srd-5e']);
    vi.stubEnv('VTT_PACKS_DIRS', own);
    const listed = (await vttLite().gameSystems.GET().json()) as { game_systems: { id: string }[] };
    expect(listed.game_systems.map((one) => one.id).sort()).toEqual(['dh2', 'srd-5e']);
  });

  it('knows the rules packs as its game systems, by slug', async () => {
    const lite = vttLite({ packsDirs: [packsDir(), '/nowhere'] });
    expect([...readPacks([packsDir()]).keys()]).toEqual(['srd-5e']);
    const listed = (await lite.gameSystems.GET().json()) as { game_systems: { id: string; name: string }[] };
    expect(listed.game_systems.map((one) => [one.id, one.name])).toEqual([['srd-5e', 'System Reference Document 5.2']]);
    const one = await lite.gameSystem.GET(new Request('http://table.local'), { params: Promise.resolve({ id: 'srd-5e' }) });
    expect(((await one.json()) as { game_system: { slug: string } }).game_system.slug).toBe('srd-5e');
    expect(
      (await lite.gameSystem.GET(new Request('http://table.local'), { params: Promise.resolve({ id: 'dh2' }) })).status,
    ).toBe(404);
  });

  it("reads a character's sheet through the wiki: the campaign's system, their gear, their note's spells", async () => {
    wikiAnswers({ id: 'c1', game_system_id: 'srd-5e' });
    const lite = vttLite({ packsDirs: [packsDir()] });
    const answer = await lite.diceSheet.POST(ask({ sheet: { person_id: 'corin' } }));
    expect(answer.status).toBe(200);
    const { sheet } = (await answer.json()) as { sheet: Record<string, unknown> };
    expect(sheet.system).toBe('srd-5e');
    expect(sheet.has_sheet).toBe(false);
    expect(sheet.gear).toEqual([{ id: 'i1', item_id: 'staff', name: 'Quarterstaff', quantity: 1 }]);
    expect((sheet.abilities as { name: string; kind: string }[]).map((one) => [one.name, one.kind])).toEqual([
      ['Fire Bolt', 'spell'],
      ['Message', 'spell'],
      ['Shield', 'spell'],
    ]);
    const asked = vi.mocked(fetch).mock.calls.map(([url]) => String(url));
    expect(asked[0]).toBe('http://table.local/api/v1/person/corin');
  });

  it('says no system for a campaign without one or one with no pack, and 404s a person it cannot read', async () => {
    wikiAnswers({ id: 'c1', game_system_id: 'dh2' });
    const lite = vttLite({ packsDirs: [packsDir()] });
    const { sheet } = (await (await lite.diceSheet.POST(ask({ sheet: { person_id: 'corin' } }))).json()) as {
      sheet: { system: unknown };
    };
    expect(sheet.system).toBeNull();
    expect((await lite.diceSheet.POST(ask({ sheet: { person_id: 'nobody' } }))).status).toBe(404);
    expect((await lite.diceSheet.POST(ask({ sheet: {} }))).status).toBe(422);
  });

  it('lists rpg_systems as the extension it serves, and not rpg_dice', () => {
    expect(VTT_LITE_EXTENSIONS.map((one) => one.name)).toEqual(['rpg_systems']);
  });

  it("reads a note's spell lines as the builder does", () => {
    expect(spellNames('Cantrips: Light, light. Prepared: Shield, Sleep.')).toEqual(['Light', 'Shield', 'Sleep']);
    expect(spellNames(null)).toEqual([]);
  });
});
