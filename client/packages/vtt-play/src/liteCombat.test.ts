// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Lite combat (the operator, 2026-12-08, qq #139: "Turn order + attacks + HP"): rpg_combat's
 * encounters over the lite store, in the server's shapes and rules, with fixed dice.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { vttLite } from './lite';
import { modifier, ordered, overBySides, rollDice, type CombatantRow, type EncounterRow } from './liteCombat';
import { fakeStore } from './liteStoreFake';

/** The wiki's lite API: Corin (a pc) and the orc and the ogre (npcs) are in c1 (srd-5e); Wren's c2 has no pack. */
function wiki(): void {
  const answers: Record<string, unknown> = {
    '/api/v1/person/corin': { person: { id: 'corin', name: 'Corin', kind: 'pc', campaign_id: 'c1' } },
    '/api/v1/person/orc': { person: { id: 'orc', name: 'Orc', kind: 'npc', campaign_id: 'c1' } },
    '/api/v1/person/ogre': { person: { id: 'ogre', name: 'Ogre', kind: 'npc', campaign_id: 'c1' } },
    '/api/v1/person/wren': { person: { id: 'wren', name: 'Wren', kind: 'pc', campaign_id: 'c2' } },
    '/api/v1/campaign/c1': { campaign: { id: 'c1', game_system_id: 'srd-5e' } },
    '/api/v1/campaign/c2': { campaign: { id: 'c2', game_system_id: 'homebrew' } },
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

const call = (method: string, path: string, body?: unknown): Request =>
  new Request(`http://table.local/api/v1/${path}`, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
    headers: { cookie: 'session=1', 'content-type': 'application/json' },
  });
const at = (id: string) => ({ params: Promise.resolve({ id }) });

/** Dice that come up as listed, then 10s. */
function dice(...faces: number[]) {
  return (sides: number) => {
    const face = faces.shift() ?? 10;
    if (face > sides) throw new Error(`a d${sides} can't show ${face}`);
    return face;
  };
}

/** A store seeded with srd-5e's templates, and a way to give a character a template's value. */
async function table(draw: (sides: number) => number) {
  const store = fakeStore();
  const lite = vttLite({ prisma: store.prisma, ownerOf: () => 'owner-1', draw });
  await lite.builderOptions.POST(call('POST', 'builder/options', { options: { person_id: 'corin' } }));
  const give = async (personId: string, kind: string, slug: string, value: number | null = null) => {
    const trait = store.traits.rows.find((one) => one.gameSystemId === 'srd-5e' && one.kind === kind && one.slug === slug);
    if (trait === undefined) throw new Error(`no ${kind} ${slug}`);
    await store.held.create({ data: { personId, traitId: trait.id, value, createdById: 'owner-1' } });
  };
  return { ...store, lite, give };
}

type Order = {
  encounter: {
    id: string;
    status: string;
    round: number;
    current_combatant_id: string | null;
    over_reason: string | null;
    combatants: { id: string; person_id: string; initiative: number | null; is_defeated: boolean }[];
  };
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('lite combat rules', () => {
  it('rolls dice formulas, and reads a modifier as the SRD does', () => {
    expect(rollDice('2d6+3', dice(4, 5)).total).toBe(12);
    expect(rollDice('1d8-1', dice(1)).total).toBe(0);
    expect(rollDice('1', dice()).total).toBe(1);
    expect(() => rollDice('banana', dice())).toThrow("lite can't roll banana");
    expect([modifier(8), modifier(10), modifier(15), modifier(20)]).toEqual([-1, 0, 2, 5]);
  });

  it('orders by initiative, the characteristic, the roll-off and name; the unrolled last', () => {
    const one = (id: string, initiative: number | null, tiebreak: number | null, rollOff: number | null, name: string) =>
      ({ id, initiative, tiebreak, rollOff, name }) as CombatantRow;
    const sorted = ordered([
      one('a', null, null, null, 'Ash'),
      one('b', 12, 10, 3, 'Bryn'),
      one('c', 12, 14, 1, 'Cass'),
      one('d', 12, 10, 9, 'Dov'),
      one('e', 18, 8, 1, 'Eli'),
    ]);
    expect(sorted.map((row) => row.id)).toEqual(['e', 'c', 'd', 'b', 'a']);
  });

  it('ends a fight on its sides only when the foes are down', () => {
    const fight = { status: 'running', round: 1 } as EncounterRow;
    const member = (personId: string, hostileTo: string[], isDefeated = false) =>
      ({ personId, hostileTo: JSON.stringify(hostileTo), isDefeated, disposition: null }) as CombatantRow;
    expect(overBySides(fight, [member('a', ['b']), member('b', [])])).toBeNull();
    expect(overBySides(fight, [member('a', ['b']), member('b', [], true)])).toBe('foes_down');
    expect(overBySides(fight, [member('a', []), member('b', [])])).toBeNull();
    expect(overBySides({ ...fight, round: 2 }, [member('a', []), member('b', [])])).toBe('no_hostiles');
  });
});

describe('lite combat routes', () => {
  it('runs a fight: initiative, turns, a weapon attack, and the end when the foe falls', async () => {
    wiki();
    // Initiative: Corin d20 15 (+2 Dex), roll-off 3; the orc d20 5 (+0), roll-off 7.
    // Corin's Longsword: d20 12 + 3 Str + 2 Proficiency = 17 against AC 13; 1d8 8 + 3 = 11.
    const { lite, give, states, combatants } = await table(dice(15, 3, 5, 7, 12, 8));
    for (const [slug, value] of [
      ['strength', 16],
      ['dexterity', 14],
    ] as const)
      await give('corin', 'characteristic', slug, value);
    await give('corin', 'resource', 'hit-points', 12);
    await give('corin', 'resource', 'level', 1);
    await give('corin', 'weapon', 'longsword');
    await give('orc', 'characteristic', 'dexterity', 10);
    await give('orc', 'resource', 'hit-points', 5);
    await give('orc', 'resource', 'armor-class', 13);

    const begun = await lite.encounterBegin.POST(
      call('POST', 'encounter/begin', {
        begin: {
          campaign_id: 'c1',
          person_ids: ['corin', 'orc'],
          dispositions: { orc: { disposition: 'hostile', hostile_to: ['corin'] } },
        },
      }),
    );
    expect(begun.status).toBe(200);
    const fight = ((await begun.json()) as Order).encounter;
    expect([fight.status, fight.round]).toEqual(['running', 1]);
    expect(fight.combatants.map((one) => [one.person_id, one.initiative])).toEqual([
      ['corin', 17],
      ['orc', 5],
    ]);
    expect(fight.current_combatant_id).toBe(fight.combatants[0]!.id);
    expect(combatants.rows.map((one) => one.hp)).toEqual([12, 5]);

    const current = (await (
      await lite.encounterCurrent.POST(call('POST', 'encounter/current', { current: { campaign_id: 'c1' } }))
    ).json()) as Order;
    expect(current.encounter.id).toBe(fight.id);

    type Options = {
      combat_options: {
        turn: boolean;
        action_available: boolean;
        actions: { id: string; name: string; summary: string; targets: string[] }[];
        targets: { person_id: string; hostile: boolean; hp: number }[];
      };
    };
    const options = (await (
      await lite.encounterOptions.POST(
        call('POST', `encounter/${fight.id}/options`, { combat_options: { person_id: 'corin' } }),
        at(fight.id),
      )
    ).json()) as Options;
    expect([options.combat_options.turn, options.combat_options.action_available]).toEqual([true, true]);
    expect(options.combat_options.actions.map((one) => [one.id, one.summary])).toEqual([
      ['attack:longsword', '+5 to hit, 1d8+3 slashing; melee'],
      ['attack:unarmed-strike', '+5 to hit, 1+3 bludgeoning; melee'],
    ]);
    expect(options.combat_options.targets).toEqual([{ person_id: 'orc', name: 'Orc', hostile: true, hp: 5 }]);

    // The orc can't act out of turn.
    const early = await lite.encounterAction.POST(
      call('POST', `encounter/${fight.id}/action`, {
        combat_action: { person_id: 'orc', action_id: 'attack:unarmed-strike', target_ids: ['corin'] },
      }),
      at(fight.id),
    );
    expect(early.status).toBe(422);

    const struck = (await (
      await lite.encounterAction.POST(
        call('POST', `encounter/${fight.id}/action`, {
          combat_action: { person_id: 'corin', action_id: 'attack:longsword', target_ids: ['orc'] },
        }),
        at(fight.id),
      )
    ).json()) as { combat_action: Record<string, unknown> };
    expect(struck.combat_action).toMatchObject({
      hit: true,
      critical: false,
      roll: 12,
      total: 17,
      target_ac: 13,
      damage: 11,
      target_hp: 0,
      target_defeated: true,
      encounter_ended: true,
    });
    // The orc's hit points outlast the fight; an npc gains no at-zero condition.
    expect(states.rows.map((one) => [one.personId, one.hp, one.conditions])).toEqual([['orc', 0, null]]);
    const after = (await (
      await lite.encounterOrder.GET(call('GET', `encounter/${fight.id}/order`), at(fight.id))
    ).json()) as Order;
    expect(after.encounter.status).toBe('ended');
    const none = (await (
      await lite.encounterCurrent.POST(call('POST', 'encounter/current', { current: { campaign_id: 'c1' } }))
    ).json()) as {
      encounter: unknown;
    };
    expect(none.encounter).toBeNull();
  });

  it("passes turns into a new round, and keeps a pc's hit points and at-zero condition into the next fight", async () => {
    wiki();
    // Initiative: Corin d20 2, roll-off 1; the ogre d20 19, roll-off 1.
    // The ogre's Greataxe, a natural 20: 2d12 (12, 12) + 4 Str = 28, Corin's 3 hit points to 0.
    const { lite, give, states, combatants } = await table(dice(2, 1, 19, 1, 20, 12, 12));
    await give('corin', 'characteristic', 'dexterity', 10);
    await give('corin', 'resource', 'hit-points', 3);
    await give('ogre', 'characteristic', 'strength', 19);
    await give('ogre', 'characteristic', 'dexterity', 8);
    await give('ogre', 'resource', 'hit-points', 30);
    await give('ogre', 'weapon', 'greataxe');

    const begin = (await (
      await lite.encounterBegin.POST(
        call('POST', 'encounter/begin', {
          begin: { campaign_id: 'c1', person_ids: ['corin', 'ogre'], dispositions: { ogre: { hostile_to: ['corin'] } } },
        }),
      )
    ).json()) as Order;
    const fight = begin.encounter;
    const [ogre, corin] = fight.combatants;
    expect([ogre!.person_id, corin!.person_id]).toEqual(['ogre', 'corin']);

    const turn = async () =>
      (
        (await (
          await lite.encounterNext.POST(call('POST', `encounter/${fight.id}/next`, { control: {} }), at(fight.id))
        ).json()) as Order
      ).encounter;
    expect([(await turn()).current_combatant_id, fight.round]).toEqual([corin!.id, 1]);
    const second = await turn();
    expect([second.current_combatant_id, second.round]).toEqual([ogre!.id, 2]);

    const struck = (await (
      await lite.encounterAction.POST(
        call('POST', `encounter/${fight.id}/action`, {
          combat_action: { person_id: 'ogre', action_id: 'attack:greataxe', target_ids: ['corin'] },
        }),
        at(fight.id),
      )
    ).json()) as { combat_action: Record<string, unknown> };
    expect(struck.combat_action).toMatchObject({
      hit: true,
      critical: true,
      natural_roll: 20,
      damage: 28,
      target_hp: 0,
      encounter_ended: true,
    });
    expect(states.rows.map((one) => [one.personId, one.hp, one.conditions])).toEqual([['corin', 0, '["Unconscious"]']]);

    // The next fight starts Corin at 0, defeated, and the ogre acts first.
    const again = (await (
      await lite.encounterBegin.POST(
        call('POST', 'encounter/begin', { begin: { campaign_id: 'c1', person_ids: ['corin', 'ogre'] } }),
      )
    ).json()) as Order;
    const down = again.encounter.combatants.find((one) => one.person_id === 'corin')!;
    expect(down.is_defeated).toBe(true);
    expect(combatants.rows.find((one) => one.id === down.id)!.hp).toBe(0);
    expect(again.encounter.current_combatant_id).not.toBe(down.id);
  });

  it('keeps encounters and combatants: create, list, add, change and take out', async () => {
    wiki();
    const { lite } = await table(dice());
    const made = await lite.encounters.POST(call('POST', 'encounter', { encounter: { campaign_id: 'c1', name: 'Ambush' } }));
    expect(made.status).toBe(201);
    const { encounter } = (await made.json()) as { encounter: { id: string; name: string; status: string } };
    expect([encounter.name, encounter.status]).toEqual(['Ambush', 'setup']);
    const listed = (await (await lite.encounters.GET(call('GET', 'encounter?campaign_id=c1'))).json()) as {
      encounters: { id: string }[];
    };
    expect(listed.encounters.map((one) => one.id)).toEqual([encounter.id]);

    const added = await lite.combatants.POST(
      call('POST', 'combatant', { combatant: { encounter_id: encounter.id, person_id: 'orc' } }),
    );
    expect(added.status).toBe(201);
    const { combatant } = (await added.json()) as { combatant: { id: string; name: string } };
    expect(combatant.name).toBe('Orc');
    const elsewhere = await lite.combatants.POST(
      call('POST', 'combatant', { combatant: { encounter_id: encounter.id, person_id: 'wren' } }),
    );
    expect(elsewhere.status).toBe(422);

    const set = (await (
      await lite.combatant.PUT(
        call('PUT', `combatant/${combatant.id}`, { combatant: { initiative: 14, is_hidden: true } }),
        at(combatant.id),
      )
    ).json()) as { combatant: { initiative: number; is_hidden: boolean } };
    expect([set.combatant.initiative, set.combatant.is_hidden]).toEqual([14, true]);
    const gone = await lite.combatant.DELETE(call('DELETE', `combatant/${combatant.id}`), at(combatant.id));
    expect(gone.status).toBe(204);
    const left = (await (await lite.combatants.GET(call('GET', `combatant?encounter_id=${encounter.id}`))).json()) as {
      combatants: unknown[];
    };
    expect(left.combatants).toEqual([]);
  });

  it("answers the server's refusals: unknown 404, no pack 422, no store 501, cross-site 403", async () => {
    wiki();
    const { lite, prisma, encounters } = await table(dice());
    expect((await lite.encounterOrder.GET(call('GET', 'encounter/nope/order'), at('nope'))).status).toBe(404);
    const unseen = await lite.encounters.POST(call('POST', 'encounter', { encounter: { campaign_id: 'c9' } }));
    expect(unseen.status).toBe(404);
    const homebrew = await lite.encounterBegin.POST(
      call('POST', 'encounter/begin', { begin: { campaign_id: 'c2', person_ids: ['wren'] } }),
    );
    expect(homebrew.status).toBe(422);
    const noStore = await vttLite().encounterCurrent.POST(
      call('POST', 'encounter/current', { current: { campaign_id: 'c1' } }),
    );
    expect(noStore.status).toBe(501);
    const refusing = vttLite({
      prisma,
      ownerOf: () => {
        throw Object.assign(new Error('Cross-site requests are refused'), { status: 403 });
      },
    });
    const before = encounters.rows.length;
    expect((await refusing.encounters.POST(call('POST', 'encounter', { encounter: { campaign_id: 'c1' } }))).status).toBe(
      403,
    );
    expect(encounters.rows).toHaveLength(before);
  });
});
