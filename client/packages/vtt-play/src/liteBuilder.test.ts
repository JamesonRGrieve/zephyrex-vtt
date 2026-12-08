// @vitest-environment node
// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * The lite builder (the operator, 2026-12-08, qq #92: "The lite builder, combat and sheet read it"):
 * rpg_builder's creation routes over the lite traits store, in the server's shapes, with its rules
 * (Abilities.check_scores) and its kept roll.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { vttLite } from './lite';
import { BuilderError, checkScores, rollFormula, type AbilityMethods } from './liteBuilder';
import { fakeStore } from './liteStoreFake';

const SRD: AbilityMethods = {
  standard_array: [15, 14, 13, 12, 10, 8],
  point_buy: { pool: 27, costs: { 8: 0, 9: 1, 10: 2, 11: 3, 12: 4, 13: 5, 14: 7, 15: 9 } },
  roll: { formula: '4d6kh3', count: 6 },
};
const SIX = ['strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma'];
const scored = (values: number[]): Record<string, number> => Object.fromEntries(SIX.map((slug, at) => [slug, values[at]!]));

/** The wiki's lite API: Corin is in c1 (srd-5e), Wren in c2 (no pack); anyone else is unreadable. */
function wiki(): void {
  const answers: Record<string, unknown> = {
    '/api/v1/person/corin': { person: { id: 'corin', name: 'Corin Ashvale', campaign_id: 'c1' } },
    '/api/v1/person/wren': { person: { id: 'wren', name: 'Wren', campaign_id: 'c2' } },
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

const post = (path: string, body: unknown): Request =>
  new Request(`http://table.local/api/v1/${path}`, {
    method: 'POST',
    body: JSON.stringify(body),
    headers: { cookie: 'session=1', 'content-type': 'application/json' },
  });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('the lite builder', () => {
  it("checks scores by the pack's methods as Abilities.check_scores does", () => {
    expect(() => checkScores(SRD, SIX, 'standard_array', scored([15, 14, 13, 12, 10, 8]))).not.toThrow();
    expect(() => checkScores(SRD, SIX, 'standard_array', scored([15, 15, 13, 12, 10, 8]))).toThrow(
      'the standard array is 15, 14, 13, 12, 10, 8, each used once',
    );
    expect(() => checkScores(SRD, SIX, 'point_buy', scored([15, 15, 15, 8, 8, 8]))).not.toThrow();
    expect(() => checkScores(SRD, SIX, 'point_buy', scored([15, 15, 15, 9, 8, 8]))).toThrow(
      'those cost 28 points; the pool is 27',
    );
    expect(() => checkScores(SRD, SIX, 'point_buy', scored([16, 8, 8, 8, 8, 8]))).toThrow('point buy scores are 8 to 15');
    expect(() => checkScores(SRD, SIX, 'roll', scored([12, 11, 10, 9, 8, 7]))).toThrow('roll the scores first');
    expect(() => checkScores(SRD, SIX, 'roll', scored([12, 11, 10, 9, 8, 7]), [7, 8, 9, 10, 11, 12])).not.toThrow();
    expect(() => checkScores(SRD, SIX.slice(1), 'standard_array', scored([15, 14, 13, 12, 10, 8]))).toThrow(
      "give one score per ability (missing [], unknown ['strength'])",
    );
    expect(() => checkScores(SRD, SIX, 'luck', scored([15, 14, 13, 12, 10, 8]))).toThrow(BuilderError);
  });

  it('rolls a formula, keeping the highest or lowest, with every die reported', () => {
    const dice = [3, 6, 1, 5];
    const fixed = () => dice.shift()!;
    expect(rollFormula('4d6kh3', fixed)).toEqual({ total: 14, dice: [3, 6, 1, 5] });
    expect(rollFormula('2d20kl1', () => 7)).toEqual({ total: 7, dice: [7, 7] });
    expect(rollFormula('3d6').dice).toHaveLength(3);
    expect(() => rollFormula('d6+2')).toThrow(BuilderError);
  });

  it('sets the scores by a method and by the kept roll, as the characteristics the sheet reads', async () => {
    wiki();
    const { prisma, rolls, held } = fakeStore();
    const lite = vttLite({ prisma, ownerOf: () => 'owner-1' });

    const options = (await (
      await lite.builderOptions.POST(post('builder/options', { options: { person_id: 'corin' } }))
    ).json()) as {
      builder: {
        system: string;
        gm: boolean;
        can_set: boolean;
        rolled: unknown;
        abilities: { slug: string; score: number | null }[];
      };
    };
    expect(options.builder.system).toBe('srd-5e');
    expect([options.builder.gm, options.builder.can_set, options.builder.rolled]).toEqual([true, true, null]);
    expect(options.builder.abilities.map((one) => [one.slug, one.score])).toEqual(SIX.map((slug) => [slug, null]));

    const set = await lite.builderAbilities.POST(
      post('builder/abilities', {
        abilities: { person_id: 'corin', method: 'standard_array', scores: scored([15, 14, 13, 12, 10, 8]) },
      }),
    );
    expect(set.status).toBe(200);
    const after = ((await set.json()) as { builder: { abilities: { score: number }[] } }).builder;
    expect(after.abilities.map((one) => one.score)).toEqual([15, 14, 13, 12, 10, 8]);
    expect(held.rows.every((row) => row.createdById === 'owner-1')).toBe(true);

    const bad = await lite.builderAbilities.POST(
      post('builder/abilities', {
        abilities: { person_id: 'corin', method: 'standard_array', scores: scored([15, 15, 13, 12, 10, 8]) },
      }),
    );
    expect(bad.status).toBe(422);

    const first = (await (
      await lite.builderAbilityRoll.POST(post('builder/ability-roll', { roll: { person_id: 'corin' } }))
    ).json()) as {
      scores: number[];
      dice: number[][];
      used: boolean;
    };
    expect(first.scores).toHaveLength(6);
    expect(first.dice.every((one) => one.length === 4)).toBe(true);
    expect(first.used).toBe(false);
    // The kept roll comes back until it is rolled again.
    const kept = await (
      await lite.builderAbilityRoll.POST(post('builder/ability-roll', { roll: { person_id: 'corin' } }))
    ).json();
    expect(kept).toEqual(first);
    expect(rolls.rows).toHaveLength(1);

    const fromRoll = await lite.builderAbilities.POST(
      post('builder/abilities', { abilities: { person_id: 'corin', method: 'roll', scores: scored(first.scores) } }),
    );
    expect(fromRoll.status).toBe(200);
    expect(rolls.rows[0]!.isUsed).toBe(true);
    // Scores are written in place: still one row per characteristic.
    expect(held.rows).toHaveLength(6);

    const sheet = (await (await lite.diceSheet.POST(post('dice/sheet', { sheet: { person_id: 'corin' } }))).json()) as {
      sheet: { has_sheet: boolean; characteristics: { slug: string; value: number }[] };
    };
    expect(sheet.sheet.has_sheet).toBe(true);
    expect(sheet.sheet.characteristics.find((one) => one.slug === 'strength')?.value).toBe(first.scores[0]);

    await lite.builderAbilityRoll.POST(post('builder/ability-roll', { roll: { person_id: 'corin', again: true } }));
    expect(rolls.rows).toHaveLength(2);
  });

  it("offers the pack's creation steps and records one choice per kind", async () => {
    wiki();
    const { prisma, traits, held } = fakeStore();
    const lite = vttLite({ prisma, ownerOf: () => 'owner-1' });
    // Seed first (the options route does), then the campaign's own classes and a system background.
    await lite.builderOptions.POST(post('builder/options', { options: { person_id: 'corin' } }));
    await traits.createMany({
      data: [
        { name: 'Wizard', kind: 'class', campaignId: 'c1', createdById: 'owner-1' },
        { name: 'cleric', kind: 'class', campaignId: 'c1', createdById: 'owner-1' },
        { name: 'Acolyte', kind: 'background', gameSystemId: 'srd-5e', createdById: 'SYSTEM' },
        { name: 'Elsewhere', kind: 'class', campaignId: 'c9', createdById: 'owner-1' },
      ],
    });
    const wizard = traits.rows.find((one) => one.name === 'Wizard')!.id;
    const cleric = traits.rows.find((one) => one.name === 'cleric')!.id;
    const elsewhere = traits.rows.find((one) => one.name === 'Elsewhere')!.id;

    type Choices = {
      builder: {
        steps: {
          step: number;
          name: string;
          choices: { kind: string; chosen: { name: string } | null; options: { name: string }[] }[];
        }[];
      };
    };
    const listed = (await (
      await lite.builderChoices.POST(post('builder/choices', { choices: { person_id: 'corin' } }))
    ).json()) as Choices;
    expect(listed.builder.steps.map((one) => one.name)).toEqual([
      'Choose a Class',
      'Character Origin',
      'Ability Scores',
      'Alignment',
      'Character Creation Details',
    ]);
    const classes = listed.builder.steps[0]!.choices[0]!;
    expect([classes.kind, classes.chosen, classes.options.map((one) => one.name)]).toEqual([
      'class',
      null,
      ['cleric', 'Wizard'],
    ]);
    expect(listed.builder.steps[1]!.choices.map((one) => [one.kind, one.options.map((option) => option.name)])).toEqual([
      ['background', ['Acolyte']],
      ['species', []],
    ]);

    const choose = (kind: string, traitId: string) =>
      lite.builderChoose.POST(post('builder/choose', { choose: { person_id: 'corin', kind, trait_id: traitId } }));
    expect((await choose('class', wizard)).status).toBe(200);
    const changed = (await (await choose('class', cleric)).json()) as Choices;
    expect(changed.builder.steps[0]!.choices[0]!.chosen?.name).toBe('cleric');
    expect(held.rows.filter((row) => row.traitId === wizard || row.traitId === cleric)).toHaveLength(1);
    expect((await choose('class', elsewhere)).status).toBe(422);
    expect((await choose('alignment', cleric)).status).toBe(422);
  });

  it("answers the server's refusals: unknown person 404, no pack 422, no store 501, cross-site 403", async () => {
    wiki();
    const { prisma, held } = fakeStore();
    const lite = vttLite({ prisma, ownerOf: () => 'owner-1' });
    expect((await lite.builderOptions.POST(post('builder/options', { options: { person_id: 'stranger' } }))).status).toBe(
      404,
    );
    const homebrew = await lite.builderOptions.POST(post('builder/options', { options: { person_id: 'wren' } }));
    expect(homebrew.status).toBe(422);
    expect((await lite.builderOptions.POST(post('builder/options', { options: {} }))).status).toBe(422);
    expect((await vttLite().builderChoices.POST(post('builder/choices', { choices: { person_id: 'corin' } }))).status).toBe(
      501,
    );

    const refusing = vttLite({
      prisma,
      ownerOf: () => {
        throw Object.assign(new Error('Cross-site requests are refused'), { status: 403 });
      },
    });
    const write = await refusing.builderAbilities.POST(
      post('builder/abilities', {
        abilities: { person_id: 'corin', method: 'standard_array', scores: scored([15, 14, 13, 12, 10, 8]) },
      }),
    );
    expect(write.status).toBe(403);
    expect(held.rows).toHaveLength(0);
  });
});
