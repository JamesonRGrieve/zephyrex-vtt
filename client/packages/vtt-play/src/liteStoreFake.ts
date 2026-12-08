// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * For tests: an in-memory stand-in for an app's Prisma client with the calls the lite store makes
 * (liteTraits.ts, liteBuilder.ts, liteCombat.ts): equality filters, skip and take. Not exported by the package.
 */
import type { AbilityRollRow } from './liteBuilder';
import type { CharacterStateRow, CombatantRow, CombatPrisma, EncounterRow } from './liteCombat';
import type { PersonTraitRow, TraitRow } from './liteTraits';

type Row = Record<string, unknown> & { id: string };

/** An in-memory table answering the Prisma calls the store makes. */
export function table<T extends Row>(defaults: () => Partial<T>, prefix: string) {
  const rows: T[] = [];
  let next = 0;
  const matches = (row: T, where: Record<string, unknown> = {}): boolean =>
    Object.entries(where).every(([key, value]) => (row[key] ?? null) === value);
  const made = (data: Record<string, unknown>): T => {
    const now = new Date();
    return { ...defaults(), id: `${prefix}${++next}`, createdAt: now, updatedAt: now, ...data } as unknown as T;
  };
  return {
    rows,
    findMany: async ({ where, skip = 0, take }: { where?: Record<string, unknown>; skip?: number; take?: number }) => {
      const found = rows.filter((row) => matches(row, where));
      return found.slice(skip, take === undefined ? undefined : skip + take);
    },
    findUnique: async ({ where }: { where: { id: string } }) => rows.find((row) => row.id === where.id) ?? null,
    count: async ({ where }: { where?: Record<string, unknown> }) => rows.filter((row) => matches(row, where)).length,
    create: async ({ data }: { data: Record<string, unknown> }) => {
      const row = made(data);
      rows.push(row);
      return row;
    },
    createMany: async ({ data }: { data: Record<string, unknown>[] }) => {
      for (const one of data) rows.push(made(one));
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

/** A fresh store: its Prisma stand-in and the tables behind it. */
export function fakeStore() {
  const traits = table<TraitRow & Row>(
    () => ({
      description: null,
      kind: null,
      slug: null,
      gameSystemId: null,
      campaignId: null,
      defaultDurationSeconds: null,
    }),
    't',
  );
  const held = table<PersonTraitRow & Row>(
    () => ({
      value: null,
      rank: null,
      specialisation: null,
      startedAt: null,
      expiresAt: null,
      sourcePersonId: null,
      sourceItemInstanceId: null,
      targetLocationId: null,
      notes: null,
    }),
    'r',
  );
  const rolls = table<AbilityRollRow & Row>(() => ({ isUsed: false }), 'a');
  const encounters = table<EncounterRow & Row>(
    () => ({ sceneId: null, name: null, status: 'setup', round: 0, currentCombatantId: null, lastHostileRound: null }),
    'e',
  );
  const combatants = table<CombatantRow & Row>(
    () => ({
      personId: null,
      sceneTokenId: null,
      name: null,
      initiative: null,
      tiebreak: null,
      rollOff: null,
      isDefeated: false,
      isHidden: false,
      hp: null,
      hpMax: null,
      reactionRound: null,
      actionRound: null,
      disposition: null,
      hostileTo: null,
    }),
    'c',
  );
  const states = table<CharacterStateRow & Row>(() => ({ hp: null, hitDiceSpent: 0, exhaustion: 0, conditions: null }), 's');
  const prisma = {
    vttTrait: traits,
    vttPersonTrait: held,
    vttAbilityRoll: rolls,
    vttEncounter: encounters,
    vttCombatant: combatants,
    vttCharacterState: states,
  } as unknown as CombatPrisma;
  return { prisma, traits, held, rolls, encounters, combatants, states };
}
