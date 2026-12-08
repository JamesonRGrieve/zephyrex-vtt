// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Lite combat (the operator, 2026-12-08, qq #139: "Turn order + attacks + HP"): rpg_combat's
 * encounters over the lite store, in the server's shapes and rules.
 *
 * - The turn order: an encounter's combatants, their initiative rolled under the campaign's pack (the
 *   pack's dice + its characteristic's bonus, the characteristic breaking ties, then a d10 roll-off),
 *   start (round 1), next (a new round after the last), end, and a campaign's current fight; a fight
 *   whose foes are all down ends itself (over_by_sides "foes_down").
 * - Attacks: a combatant's weapon attacks (Attacks.py): its sheet's weapons, the pack weapons it
 *   carries (by name or base name), and the Unarmed Strike; d20 + the ability modifier + the
 *   Proficiency Bonus against the target's AC, a natural 20 a Critical Hit (the dice twice), a
 *   natural 1 a miss, the damage taken from the target's hit points (0 is defeated).
 * - Hit points that outlast the fight (VttCharacterState, Recovery.set_hp): a fight starts from what
 *   the last one left, and a player character at 0 has the pack's at-zero condition.
 *
 * Not in lite: spells, Multiattack and stat-block natural weapons, stances read from the wiki's
 * attitudes (each combatant's disposition and hostility are set directly), loot dropped on a scene.
 * Lite is one person's app, so its caller is every campaign's GM.
 */
import { randomInt } from 'node:crypto';
import { BuilderError } from './liteBuilder';
import type { BuilderPrisma } from './liteBuilder';

export type Draw = (sides: number) => number;
export const liveDraw: Draw = (sides) => randomInt(1, sides + 1);

/** The parts of a rules pack combat reads (srd-5e's). */
export interface CombatPack {
  system: string;
  characteristics: { slug: string; name: string; short?: string }[];
  test: { die?: number; no_sheet_score?: number };
  initiative?: { dice: string; characteristic: string; bonus: 'modifier' | 'tens' };
  proficiency?: { by_level: { up_to: number; bonus: number }[] };
  attack?: {
    melee: string;
    ranged: string;
    finesse: string[];
    critical: { natural: number; dice: number };
    miss: number;
  };
  armor_class?: { base: number; characteristic: string };
  weapons?: Weapon[];
  unarmed_strike?: Weapon | null;
  conditions?: { at_zero_hit_points?: string };
}

export interface Weapon {
  slug: string;
  name: string;
  melee?: boolean;
  damage: string;
  damage_type?: string | null;
  versatile?: string | null;
  properties?: string[];
  range?: { normal: number; long: number } | null;
  ability?: string | null;
}

export interface EncounterRow {
  id: string;
  createdById: string;
  campaignId: string;
  sceneId: string | null;
  name: string | null;
  status: string;
  round: number;
  currentCombatantId: string | null;
  lastHostileRound: number | null;
  createdAt: Date;
  updatedAt: Date;
}

export interface CombatantRow {
  id: string;
  createdById: string;
  encounterId: string;
  personId: string | null;
  sceneTokenId: string | null;
  name: string | null;
  initiative: number | null;
  tiebreak: number | null;
  rollOff: number | null;
  isDefeated: boolean;
  isHidden: boolean;
  hp: number | null;
  hpMax: number | null;
  reactionRound: number | null;
  actionRound: number | null;
  disposition: string | null;
  hostileTo: string | null;
}

export interface CharacterStateRow {
  id: string;
  personId: string;
  hp: number | null;
  hitDiceSpent: number;
  exhaustion: number;
  conditions: string | null;
}

type Where = Record<string, unknown>;
interface Table<Row> {
  findMany(args: { where?: Where; orderBy?: unknown; skip?: number; take?: number }): Promise<Row[]>;
  findUnique(args: { where: { id: string } }): Promise<Row | null>;
  count(args: { where?: Where }): Promise<number>;
  create(args: { data: Record<string, unknown> }): Promise<Row>;
  update(args: { where: { id: string }; data: Record<string, unknown> }): Promise<Row>;
  delete(args: { where: { id: string } }): Promise<Row>;
}

/** The lite store with combat's tables (prisma/vtt.prisma). */
export interface CombatPrisma extends BuilderPrisma {
  vttEncounter: Table<EncounterRow>;
  vttCombatant: Table<CombatantRow>;
  vttCharacterState: Table<CharacterStateRow>;
}

/**
 * An app's Prisma client whose schema carries prisma/vtt.prisma: what vttLite({ prisma }) takes. Only
 * the fragment's model delegates are required here, so any client generated from it is accepted
 * (a generated client's argument types can't be named by a hand-written interface; Zephyrex RPG,
 * gate171, 2026-12-08); lite makes only the calls CombatPrisma lists.
 */
export type LitePrismaClient = Record<
  'vttTrait' | 'vttPersonTrait' | 'vttAbilityRoll' | 'vttEncounter' | 'vttCombatant' | 'vttCharacterState',
  object
>;

/** A person as the wiki shows them. */
export interface CombatPerson {
  id: string;
  name: string | null;
  kind: string | null;
  campaign_id: string | null;
}

/** What combat needs from the app around it: the store, the wiki and the packs, as the caller. */
export interface CombatWorld {
  store: CombatPrisma;
  /** The person, when the wiki shows them to the caller; else null. */
  person(personId: string): Promise<CombatPerson | null>;
  /** Whether the wiki shows the caller this campaign. */
  campaignShown(campaignId: string): Promise<boolean>;
  /** The campaign's pack (its game system's), or null. */
  packOf(campaignId: string): Promise<CombatPack | null>;
  /** The names (and base names) of what the person carries. */
  carried(personId: string): Promise<string[]>;
  /** Who writes (the app's owner). */
  owner: string;
  draw?: Draw;
}

const STANCES = ['friendly', 'neutral', 'hostile'];

const notFound = (model: string): Error =>
  Object.assign(new Error(`Request searched ${model} and could not find the required record.`), { status: 404 });

export const modifier = (score: number): number => Math.floor((Math.trunc(score) - 10) / 2);

// Dice: a sum of dice terms (NdM) and whole numbers, as the server's damage formulas read.

export interface RollOut {
  formula: string;
  total: number;
  terms: { notation: string; dice: { value: number; kept: boolean }[]; value: number }[];
  stats: Record<string, number>;
}

const TERM = /([+-])?\s*(?:(\d*)d(\d+)|(\d+))/gy;

/** Roll a formula of dice and numbers added or taken away ("1d8+3", "2d6-1", "1"). */
export function rollDice(formula: string, draw: Draw): RollOut {
  const text = formula.replace(/\s+/g, '');
  const terms: RollOut['terms'] = [];
  let total = 0;
  TERM.lastIndex = 0;
  let at = 0;
  while (at < text.length) {
    TERM.lastIndex = at;
    const match = TERM.exec(text);
    if (match === null || (at > 0 && match[1] === undefined)) throw new BuilderError(`lite can't roll ${formula}`);
    const sign = match[1] === '-' ? -1 : 1;
    if (match[3] !== undefined) {
      const count = Number(match[2] || 1);
      const dice = Array.from({ length: count }, () => ({ value: draw(Number(match[3])), kept: true }));
      const value = dice.reduce((sum, one) => sum + one.value, 0);
      terms.push({ notation: `${count}d${match[3]}`, dice, value });
      total += sign * value;
    } else {
      total += sign * Number(match[4]);
    }
    at = TERM.lastIndex;
  }
  if (text.length === 0) throw new BuilderError('The formula is empty');
  return { formula: formula.trim(), total, terms, stats: {} };
}

export function proficiencyBonus(pack: CombatPack, level: number): number {
  for (const row of pack.proficiency?.by_level ?? []) if (level <= row.up_to) return row.bonus;
  throw new BuilderError(`no Proficiency Bonus for level ${level}`);
}

// Attacks (rpg_combat Attacks.py).

export interface Attack {
  id: string;
  name: string;
  ability: string;
  to_hit: number;
  damage: string;
  damage_type: string | null;
  range: { normal: number; long: number } | null;
  steps: Record<string, unknown>[];
}

const signed = (base: string, bonus: number): string => (bonus === 0 ? base : `${base}${bonus > 0 ? '+' : ''}${bonus}`);

export const attackSummary = (attack: Attack): string =>
  `${attack.to_hit >= 0 ? '+' : ''}${attack.to_hit} to hit, ${attack.damage}${attack.damage_type ? ` ${attack.damage_type}` : ''}; ${
    attack.range ? `range ${attack.range.normal}/${attack.range.long} ft` : 'melee'
  }`;

function abilityOf(pack: CombatPack, weapon: Weapon, scores: Record<string, number>): string {
  const rule = pack.attack!;
  const shorts = new Map(pack.characteristics.map((one) => [(one.short ?? '').toLowerCase(), one.slug]));
  const own = (weapon.ability ?? '').toLowerCase();
  if (own && shorts.has(own)) return shorts.get(own)!;
  if ((weapon.properties ?? []).includes('finesse'))
    return rule.finesse.reduce((best, slug) => ((scores[slug] ?? 10) > (scores[best] ?? 10) ? slug : best));
  return weapon.melee ? rule.melee : rule.ranged;
}

/** Each weapon's attack; the Proficiency Bonus by `level` (none without one). */
export function attacksFor(
  pack: CombatPack,
  weapons: Weapon[],
  scores: Record<string, number>,
  level: number | null,
): Attack[] {
  const bonus = level === null ? 0 : proficiencyBonus(pack, Math.max(1, Math.trunc(level)));
  return weapons.map((weapon, index) => {
    const ability = abilityOf(pack, weapon, scores);
    const mod = modifier(scores[ability] ?? pack.test.no_sheet_score ?? 10);
    return {
      id: `attack:${weapon.slug || index}`,
      name: weapon.name,
      ability,
      to_hit: mod + bonus,
      damage: signed(weapon.damage, mod),
      damage_type: weapon.damage_type ?? null,
      range: weapon.range ?? null,
      steps: [
        { step: 'ability_modifier', ability, value: mod },
        { step: 'proficiency', value: bonus },
      ],
    };
  });
}

/** A Critical Hit's damage: every die count multiplied (1d8+3 → 2d8+3). */
const doubled = (formula: string, times: number): string =>
  formula.replace(/(\d*)d(\d+)/g, (_, count: string, sides: string) => `${Number(count || 1) * times}d${sides}`);

export interface AttackResult {
  roll: number;
  total: number;
  hit: boolean;
  critical: boolean;
  damage: number;
  damage_roll: RollOut | null;
  steps: Record<string, unknown>[];
}

/** One attack roll against `targetAc` and, on a hit, its damage. */
export function resolveAttack(pack: CombatPack, attack: Attack, targetAc: number, draw: Draw): AttackResult {
  const rule = pack.attack!;
  const face = draw(pack.test.die ?? 20);
  const total = face + attack.to_hit;
  const critical = face >= rule.critical.natural;
  const hit = critical || (face !== rule.miss && total >= targetAc);
  const steps = [{ step: 'roll', value: face }, ...attack.steps, { step: 'ac', value: targetAc }];
  if (!hit) return { roll: face, total, hit: false, critical: false, damage: 0, damage_roll: null, steps };
  const rolled = rollDice(critical ? doubled(attack.damage, rule.critical.dice) : attack.damage, draw);
  return { roll: face, total, hit: true, critical, damage: Math.max(0, rolled.total), damage_roll: rolled, steps };
}

/** A creature's AC: its sheet's, else the pack's base (10 + the Dexterity modifier). */
export function armorClass(pack: CombatPack, scores: Record<string, number>, value: number | undefined): number {
  if (value !== undefined) return Math.trunc(value);
  const rule = pack.armor_class ?? { base: 10, characteristic: 'dexterity' };
  return rule.base + modifier(scores[rule.characteristic] ?? pack.test.no_sheet_score ?? 10);
}

// The order.

/** Initiative order: highest first; ties to the higher characteristic, then the roll-off; none yet last, by name. */
export function ordered(combatants: CombatantRow[]): CombatantRow[] {
  const name = (one: CombatantRow) => (one.name ?? '').toLowerCase();
  return [...combatants].sort(
    (a, b) =>
      Number(a.initiative === null) - Number(b.initiative === null) ||
      (b.initiative ?? 0) - (a.initiative ?? 0) ||
      (b.tiebreak ?? -1) - (a.tiebreak ?? -1) ||
      (b.rollOff ?? 0) - (a.rollOff ?? 0) ||
      (name(a) < name(b) ? -1 : name(a) > name(b) ? 1 : 0) ||
      (a.id < b.id ? -1 : a.id > b.id ? 1 : 0),
  );
}

export function hostileOf(one: CombatantRow): string[] {
  try {
    const found: unknown = JSON.parse(one.hostileTo ?? '[]');
    return Array.isArray(found) ? found.map(String) : [];
  } catch {
    return [];
  }
}

/** Hostility runs both ways. */
const hostileBetween = (own: Map<string, string[]>, a: string, b: string): boolean =>
  (own.get(a) ?? []).includes(b) || (own.get(b) ?? []).includes(a);

/** Whether a running fight is over by its sides (BLL_RPGCombat.over_by_sides). */
export function overBySides(encounter: EncounterRow, members: CombatantRow[]): 'foes_down' | 'no_hostiles' | null {
  if (encounter.status !== 'running') return null;
  const own = new Map(members.filter((one) => one.personId).map((one) => [one.personId!, hostileOf(one)]));
  const paired = (group: CombatantRow[]) => {
    const people = group.filter((one) => one.personId);
    return people.some((a, at) => people.slice(at + 1).some((b) => hostileBetween(own, a.personId!, b.personId!)));
  };
  const stance = (group: CombatantRow[], wanted: string) => group.some((one) => one.disposition === wanted);
  if (!paired(members) && !stance(members, 'hostile')) return encounter.round >= 2 ? 'no_hostiles' : null;
  const standing = members.filter((one) => !one.isDefeated);
  if (paired(standing) || (stance(standing, 'hostile') && stance(standing, 'friendly'))) return null;
  return 'foes_down';
}

const quietRounds = (encounter: EncounterRow): number =>
  encounter.status !== 'running' ? 0 : Math.max(0, encounter.round - 1 - (encounter.lastHostileRound ?? 0));

interface Unrolled {
  combatant_id: string;
  name: string | null;
  reason: string;
}

export class LiteCombat {
  private readonly draw: Draw;
  constructor(private readonly world: CombatWorld) {
    this.draw = world.draw ?? liveDraw;
  }

  private get store(): CombatPrisma {
    return this.world.store;
  }

  /** The encounter, when the wiki shows the caller its campaign; else a 404. */
  async encounter(encounterId: string): Promise<EncounterRow> {
    const found = encounterId ? await this.store.vttEncounter.findUnique({ where: { id: encounterId } }) : null;
    if (found === null || !(await this.world.campaignShown(found.campaignId))) throw notFound('EncounterModel');
    return found;
  }

  private members(encounter: EncounterRow): Promise<CombatantRow[]> {
    return this.store.vttCombatant.findMany({ where: { encounterId: encounter.id } });
  }

  private async pack(encounter: EncounterRow): Promise<CombatPack> {
    const pack = await this.world.packOf(encounter.campaignId);
    if (pack === null) throw new BuilderError("This campaign's game system has no rules pack yet; use a check instead");
    return pack;
  }

  async order(encounterId: string, unrolled: Unrolled[] = []) {
    const encounter = await this.encounter(encounterId);
    const members = await this.members(encounter);
    const shown = ordered(members).map((one) => ({
      id: one.id,
      name: one.name,
      person_id: one.personId,
      scene_token_id: one.sceneTokenId,
      initiative: one.initiative,
      is_defeated: one.isDefeated,
      is_hidden: one.isHidden,
      controlled: true,
      disposition: one.disposition,
      hostile_to: hostileOf(one),
    }));
    const reason = overBySides(encounter, members);
    return {
      id: encounter.id,
      name: encounter.name,
      campaign_id: encounter.campaignId,
      scene_id: encounter.sceneId,
      status: encounter.status,
      round: encounter.round,
      current_combatant_id: encounter.currentCombatantId,
      gm: true,
      combatants: shown,
      quiet_rounds: quietRounds(encounter),
      over_by_sides: reason !== null,
      over_reason: reason,
      unrolled,
      open_choices: [] as Record<string, unknown>[],
    };
  }

  async create(given: { campaign_id: string; scene_id?: string | null; name?: string | null }) {
    if (!(await this.world.campaignShown(given.campaign_id))) throw notFound('CampaignModel');
    return this.store.vttEncounter.create({
      data: {
        campaignId: given.campaign_id,
        sceneId: given.scene_id ?? null,
        name: given.name || 'Encounter',
        createdById: this.world.owner,
      },
    });
  }

  async addCombatant(given: {
    encounter_id: string;
    person_id?: string | null;
    name?: string | null;
    initiative?: number | null;
    is_hidden?: boolean;
  }) {
    const encounter = await this.encounter(given.encounter_id);
    let name = given.name ?? null;
    if (given.person_id) {
      const person = await this.world.person(given.person_id);
      if (person === null) throw notFound('PersonModel');
      if (person.campaign_id !== encounter.campaignId) throw new BuilderError('That character isn’t in this campaign');
      name ??= person.name;
    }
    return this.store.vttCombatant.create({
      data: {
        encounterId: encounter.id,
        personId: given.person_id ?? null,
        name,
        initiative: given.initiative ?? null,
        isHidden: given.is_hidden ?? false,
        createdById: this.world.owner,
      },
    });
  }

  /** start_encounter: the encounter, its combatants and their stances, initiative rolled and round 1 begun. */
  async begin(given: {
    campaign_id: string;
    person_ids: string[];
    name?: string | null;
    hidden_person_ids?: string[];
    dispositions?: Record<string, { disposition?: string | null; hostile_to?: string[] }>;
  }) {
    for (const change of Object.values(given.dispositions ?? {}))
      if (change.disposition != null && !STANCES.includes(change.disposition))
        throw new BuilderError(`A disposition is friendly, neutral or hostile, not '${change.disposition}'`);
    if (given.person_ids.length === 0) throw new BuilderError('Name the characters who fight (person_ids)');
    if (!(await this.world.campaignShown(given.campaign_id))) throw notFound('CampaignModel');
    if ((await this.world.packOf(given.campaign_id)) === null)
      throw new BuilderError("This campaign's game system has no rules pack yet; use a check instead");
    const encounter = await this.create(given);
    const hidden = new Set(given.hidden_person_ids ?? []);
    for (const personId of given.person_ids)
      await this.addCombatant({ encounter_id: encounter.id, person_id: personId, is_hidden: hidden.has(personId) });
    for (const [personId, change] of Object.entries(given.dispositions ?? {}))
      await this.setDisposition(encounter.id, personId, change.disposition ?? null, change.hostile_to ?? null);
    const rolled = await this.rollInitiative(encounter.id, false);
    const started = await this.start(encounter.id);
    return { ...started, unrolled: rolled.unrolled };
  }

  /** set_disposition: a combatant's stance toward the party and whom it is hostile to. */
  async setDisposition(encounterId: string, personId: string, disposition: string | null, hostileTo: string[] | null) {
    const encounter = await this.encounter(encounterId);
    if (disposition !== null && !STANCES.includes(disposition))
      throw new BuilderError(`A disposition is friendly, neutral or hostile, not '${disposition}'`);
    const members = await this.members(encounter);
    const people = new Set(members.map((one) => one.personId).filter(Boolean));
    const combatant = members.find((one) => one.personId === personId);
    if (combatant === undefined) throw new BuilderError('That character isn’t in this encounter');
    if (hostileTo !== null && hostileTo.some((one) => !people.has(one)))
      throw new BuilderError('hostile_to names someone who isn’t in this encounter');
    const change: Record<string, unknown> = {};
    if (disposition !== null) change.disposition = disposition;
    if (hostileTo !== null) {
      change.hostileTo = JSON.stringify(hostileTo);
      // Hostility runs both ways: anyone it no longer opposes stops opposing it.
      for (const other of members)
        if (other.personId && other.personId !== personId && !hostileTo.includes(other.personId)) {
          const theirs = hostileOf(other);
          if (theirs.includes(personId))
            await this.store.vttCombatant.update({
              where: { id: other.id },
              data: { hostileTo: JSON.stringify(theirs.filter((one) => one !== personId)) },
            });
        }
    }
    await this.store.vttCombatant.update({ where: { id: combatant.id }, data: change });
    return this.order(encounter.id);
  }

  /** The person's scores, resources and sheet weapons (the system's templates). */
  private async sheet(personId: string, system: string) {
    const templates = new Map(
      (await this.store.vttTrait.findMany({ where: { gameSystemId: system, campaignId: null } })).map((one) => [
        one.id,
        one,
      ]),
    );
    const scores: Record<string, number> = {};
    const resources: Record<string, number> = {};
    const weapons: string[] = [];
    for (const row of await this.store.vttPersonTrait.findMany({ where: { personId } })) {
      const trait = templates.get(row.traitId);
      if (trait === undefined || !trait.slug) continue;
      if (trait.kind === 'characteristic' && row.value !== null) scores[trait.slug] = row.value;
      else if (trait.kind === 'resource' && row.value !== null) resources[trait.slug] = row.value;
      else if (trait.kind === 'weapon') weapons.push(trait.slug);
    }
    return { scores, resources, weapons };
  }

  async rollInitiative(encounterId: string, reroll: boolean) {
    const encounter = await this.encounter(encounterId);
    const pack = await this.pack(encounter);
    const unrolled: Unrolled[] = [];
    for (const one of await this.members(encounter)) {
      if (one.initiative !== null && !reroll) continue;
      if (one.personId === null) {
        unrolled.push({ combatant_id: one.id, name: one.name, reason: 'No character to roll for' });
        continue;
      }
      const rule = pack.initiative;
      if (rule === undefined) {
        unrolled.push({ combatant_id: one.id, name: one.name, reason: `${pack.system}'s pack has no initiative rule yet` });
        continue;
      }
      const { scores } = await this.sheet(one.personId, pack.system);
      const value = scores[rule.characteristic] ?? pack.test.no_sheet_score;
      if (value === undefined) {
        const named = pack.characteristics.find((stat) => stat.slug === rule.characteristic)?.name ?? rule.characteristic;
        unrolled.push({
          combatant_id: one.id,
          name: one.name,
          reason: `${one.name ?? 'This character'} has no ${named} to roll initiative with`,
        });
        continue;
      }
      const bonus = rule.bonus === 'tens' ? Math.floor(Math.trunc(value) / 10) : modifier(value);
      const rolled = rollDice(rule.dice, this.draw).total + bonus;
      await this.store.vttCombatant.update({
        where: { id: one.id },
        data: { initiative: rolled, tiebreak: value, rollOff: this.draw(10) },
      });
    }
    return this.order(encounter.id, unrolled);
  }

  /** The character's lasting state's hit points (none: the sheet's maximum). */
  private async lastingHp(personId: string): Promise<number | null> {
    const [row] = await this.store.vttCharacterState.findMany({ where: { personId } });
    return row?.hp ?? null;
  }

  /** A combatant's hit points from its sheet, once: from what the last fight (or a rest) left. */
  private async fillHitPoints(one: CombatantRow, resources: Record<string, number>): Promise<CombatantRow> {
    if (one.hpMax !== null || resources['hit-points'] === undefined || one.personId === null) return one;
    const hpMax = Math.trunc(resources['hit-points']);
    const lasting = await this.lastingHp(one.personId);
    const hp = lasting === null ? hpMax : Math.min(lasting, hpMax);
    return this.store.vttCombatant.update({
      where: { id: one.id },
      data: { hp, hpMax, ...(hp === 0 ? { isDefeated: true } : {}) },
    });
  }

  async start(encounterId: string) {
    const encounter = await this.encounter(encounterId);
    if (encounter.status === 'ended') throw new BuilderError('This encounter has ended');
    const pack = await this.pack(encounter);
    for (const one of await this.members(encounter))
      if (one.personId !== null && one.hpMax === null)
        await this.fillHitPoints(one, (await this.sheet(one.personId, pack.system)).resources);
    const members = ordered(await this.members(encounter));
    const acting = members.filter((one) => !one.isDefeated);
    if (acting.length === 0) throw new BuilderError('No one is left to fight');
    await this.store.vttEncounter.update({
      where: { id: encounter.id },
      data: { status: 'running', round: 1, currentCombatantId: acting[0]!.id },
    });
    return this.order(
      encounter.id,
      members
        .filter((one) => one.initiative === null)
        .map((one) => ({
          combatant_id: one.id,
          name: one.name,
          reason: 'No initiative yet: acts last until the GM sets it',
        })),
    );
  }

  /** End a running fight whose foes are all down; true when it ended. */
  private async endIfWon(encounterId: string): Promise<boolean> {
    const encounter = (await this.store.vttEncounter.findUnique({ where: { id: encounterId } }))!;
    if (overBySides(encounter, await this.members(encounter)) !== 'foes_down') return false;
    await this.store.vttEncounter.update({
      where: { id: encounter.id },
      data: { status: 'ended', currentCombatantId: null },
    });
    return true;
  }

  async next(encounterId: string) {
    const encounter = await this.encounter(encounterId);
    if (encounter.status === 'ended') return this.order(encounter.id);
    if (encounter.status !== 'running') throw new BuilderError('This encounter isn’t running');
    if (await this.endIfWon(encounter.id)) return this.order(encounter.id);
    const members = ordered(await this.members(encounter));
    const acting = members.filter((one) => !one.isDefeated);
    if (acting.length === 0) throw new BuilderError('No one is left to fight');
    const at = members.findIndex((one) => one.id === encounter.currentCombatantId);
    const following = members.slice(at + 1).filter((one) => !one.isDefeated);
    const [upcoming, round] =
      following.length > 0 ? [following[0]!, encounter.round || 1] : [acting[0]!, (encounter.round || 1) + 1];
    await this.store.vttEncounter.update({ where: { id: encounter.id }, data: { round, currentCombatantId: upcoming.id } });
    return this.order(encounter.id);
  }

  async end(encounterId: string) {
    const encounter = await this.encounter(encounterId);
    await this.store.vttEncounter.update({
      where: { id: encounter.id },
      data: { status: 'ended', currentCombatantId: null },
    });
    return this.order(encounter.id);
  }

  /** A campaign's fight in progress (running, else the newest in setup), or null. */
  async current(campaignId: string) {
    if (!(await this.world.campaignShown(campaignId))) return null;
    const found = (await this.store.vttEncounter.findMany({ where: { campaignId } })).filter(
      (one) => one.status !== 'ended',
    );
    found.sort(
      (a, b) =>
        Number(a.status !== 'running') - Number(b.status !== 'running') || b.createdAt.getTime() - a.createdAt.getTime(),
    );
    return found.length === 0 ? null : this.order(found[0]!.id);
  }

  /** A combatant's row, attacks and AC, its hit points filled from the sheet. */
  private async fighter(encounter: EncounterRow, pack: CombatPack, personId: string) {
    const combatant = (await this.members(encounter)).find((one) => one.personId === personId);
    if (combatant === undefined) throw new BuilderError('That character isn’t in this encounter');
    if (pack.attack === undefined) throw new BuilderError(`${pack.system}'s pack has no attack rules yet`);
    const { scores, resources, weapons: held } = await this.sheet(personId, pack.system);
    const bySlug = new Map((pack.weapons ?? []).map((one) => [one.slug, one]));
    const byName = new Map((pack.weapons ?? []).map((one) => [one.name.toLowerCase(), one.slug]));
    for (const name of await this.world.carried(personId)) {
      const slug = byName.get(name.toLowerCase());
      if (slug !== undefined && !held.includes(slug)) held.push(slug);
    }
    const weapons = held.map((slug) => bySlug.get(slug)).filter((one): one is Weapon => one !== undefined);
    const unarmed = pack.unarmed_strike;
    if (unarmed && !weapons.some((one) => one.slug === unarmed.slug)) weapons.push(unarmed);
    const bonus = resources['proficiency-bonus'];
    const attacks = attacksFor(pack, weapons, scores, bonus !== undefined ? null : (resources.level ?? null));
    if (bonus !== undefined)
      for (const one of attacks) {
        one.to_hit += Math.trunc(bonus);
        one.steps = one.steps.map((step) =>
          step.step === 'proficiency' ? { step: 'proficiency', value: Math.trunc(bonus) } : step,
        );
      }
    return {
      combatant: await this.fillHitPoints(combatant, resources),
      attacks,
      ac: armorClass(pack, scores, resources['armor-class']),
    };
  }

  async options(encounterId: string, personId: string) {
    const encounter = await this.encounter(encounterId);
    const pack = await this.pack(encounter);
    const { combatant, attacks } = await this.fighter(encounter, pack, personId);
    const everyone = await this.members(encounter);
    const own = new Map(everyone.filter((one) => one.personId).map((one) => [one.personId!, hostileOf(one)]));
    const targets = [];
    for (const other of everyone) {
      if (other.id === combatant.id || other.isDefeated || other.personId === null) continue;
      const who = await this.world.person(other.personId);
      if (who === null) continue;
      targets.push({
        person_id: who.id,
        name: other.name || who.name || '',
        hostile: hostileBetween(own, personId, other.personId),
        hp: other.hp,
      });
    }
    const turn = encounter.status === 'running' && encounter.currentCombatantId === combatant.id;
    const ids = targets.map((one) => one.person_id);
    return {
      encounter_id: encounter.id,
      person_id: personId,
      turn,
      action_available: turn && combatant.actionRound !== encounter.round,
      reaction: { available: encounter.status === 'running' && combatant.reactionRound !== encounter.round, trigger: null },
      actions: attacks.map((one) => ({
        id: one.id,
        kind: 'attack' as const,
        name: one.name,
        needs_target: true,
        targets: ids,
        slot_levels: [] as number[],
        summary: attackSummary(one),
      })),
      targets,
      reach: 'unchecked' as const,
      hp: combatant.hp,
      hp_max: combatant.hpMax,
    };
  }

  /** Recovery.set_hp: hit points kept in 0..the maximum, the at-zero condition, and any running fight's combatant. */
  private async setHp(person: CombatPerson, hp: number, hpMax: number | null, pack: CombatPack): Promise<void> {
    const [row] = await this.store.vttCharacterState.findMany({ where: { personId: person.id } });
    const kept = Math.max(0, hpMax === null ? hp : Math.min(hp, hpMax));
    let conditions: string[] = [];
    try {
      const found: unknown = JSON.parse(row?.conditions ?? '[]');
      conditions = Array.isArray(found) ? found.map(String) : [];
    } catch {
      conditions = [];
    }
    const before = row?.hp ?? hpMax;
    const atZero = pack.conditions?.at_zero_hit_points;
    if (atZero && person.kind === 'pc') {
      if (kept === 0 && !conditions.includes(atZero)) conditions.push(atZero);
      else if (kept > 0 && before === 0) conditions = conditions.filter((one) => one !== atZero);
    }
    const data = { hp: kept, conditions: conditions.length > 0 ? JSON.stringify(conditions) : null };
    if (row === undefined)
      await this.store.vttCharacterState.create({ data: { personId: person.id, ...data, createdById: this.world.owner } });
    else
      await this.store.vttCharacterState.update({ where: { id: row.id }, data: { ...data, updatedById: this.world.owner } });
    for (const one of await this.store.vttCombatant.findMany({ where: { personId: person.id } })) {
      const fight = await this.store.vttEncounter.findUnique({ where: { id: one.encounterId } });
      if (fight !== null && fight.status !== 'ended' && one.hpMax !== null)
        await this.store.vttCombatant.update({ where: { id: one.id }, data: { hp: kept, isDefeated: kept === 0 } });
    }
  }

  async act(
    encounterId: string,
    given: {
      person_id: string;
      action_id: string;
      target_ids: string[];
      use_reaction?: boolean;
      slot_level?: number | null;
    },
  ) {
    const encounter = await this.encounter(encounterId);
    const options = await this.options(encounterId, given.person_id);
    const action = options.actions.find((one) => one.id === given.action_id);
    if (action === undefined)
      throw new BuilderError("That isn't one of this combatant's actions now; combat_options lists them");
    if (given.use_reaction) {
      if (!options.reaction.available) throw new BuilderError('Its reaction is already used this round');
    } else if (!options.action_available)
      throw new BuilderError("It isn't this combatant's turn, or its action is already taken this round");
    if (given.slot_level != null) throw new BuilderError('A weapon attack or a cantrip takes no spell slot');
    if (given.target_ids.length !== 1 || !action.targets.includes(given.target_ids[0]!))
      throw new BuilderError("Name one target from the action's targets");
    const pack = await this.pack(encounter);
    const { combatant, attacks } = await this.fighter(encounter, pack, given.person_id);
    const { combatant: target, ac } = await this.fighter(encounter, pack, given.target_ids[0]!);
    const outcome = resolveAttack(
      pack,
      attacks.find((one) => one.id === action.id)!,
      ac,
      this.draw,
    );
    await this.store.vttCombatant.update({
      where: { id: combatant.id },
      data: given.use_reaction ? { reactionRound: encounter.round } : { actionRound: encounter.round },
    });
    await this.store.vttEncounter.update({ where: { id: encounter.id }, data: { lastHostileRound: encounter.round } });
    let hp = target.hp;
    let defeated = target.isDefeated;
    if (outcome.hit && hp !== null) {
      hp = Math.max(0, hp - outcome.damage);
      defeated = hp === 0;
      await this.store.vttCombatant.update({ where: { id: target.id }, data: { hp, isDefeated: defeated } });
      const person = await this.world.person(target.personId!);
      if (person !== null) await this.setHp(person, hp, target.hpMax, pack);
    }
    const ended = defeated && (await this.endIfWon(encounter.id));
    const die = pack.test.die ?? 20;
    return {
      encounter_id: encounter.id,
      person_id: given.person_id,
      action_id: action.id,
      name: action.name,
      target_id: given.target_ids[0]!,
      hit: outcome.hit,
      critical: outcome.critical,
      strikes: [] as Record<string, unknown>[],
      roll: outcome.roll,
      natural_roll: outcome.roll === 1 || outcome.roll === die ? outcome.roll : null,
      total: outcome.total,
      target_ac: ac,
      damage: outcome.damage,
      damage_roll: outcome.damage_roll,
      slot_level: null,
      healed: null,
      save_ability: null,
      save_dc: null,
      saved: null,
      target_hp: hp,
      target_defeated: defeated,
      dropped: 0,
      encounter_ended: ended,
      steps: outcome.steps,
    };
  }

  /** A campaign's encounters, newest first. */
  async encounters(campaignId: string): Promise<EncounterRow[]> {
    if (!(await this.world.campaignShown(campaignId))) throw notFound('CampaignModel');
    const rows = await this.store.vttEncounter.findMany({ where: { campaignId } });
    return rows.sort((a, b) => b.createdAt.getTime() - a.createdAt.getTime() || (a.id < b.id ? -1 : 1));
  }

  /** An encounter's combatants, in initiative order. */
  async combatants(encounterId: string): Promise<CombatantRow[]> {
    return ordered(await this.members(await this.encounter(encounterId)));
  }

  /** Take a combatant out of its encounter (as the server's CombatantModel delete). */
  async removeCombatant(combatantId: string): Promise<void> {
    const found = combatantId ? await this.store.vttCombatant.findUnique({ where: { id: combatantId } }) : null;
    if (found === null) throw notFound('CombatantModel');
    await this.encounter(found.encounterId).catch(() => {
      throw notFound('CombatantModel');
    });
    await this.store.vttCombatant.delete({ where: { id: found.id } });
  }

  async setCombatant(
    combatantId: string,
    given: { name?: string | null; initiative?: number | null; is_defeated?: boolean; is_hidden?: boolean },
  ) {
    const found = combatantId ? await this.store.vttCombatant.findUnique({ where: { id: combatantId } }) : null;
    if (found === null) throw notFound('CombatantModel');
    await this.encounter(found.encounterId).catch(() => {
      throw notFound('CombatantModel');
    });
    const data: Record<string, unknown> = {};
    if (given.name !== undefined) data.name = given.name;
    if (given.initiative !== undefined) data.initiative = given.initiative;
    if (given.is_defeated !== undefined) data.isDefeated = given.is_defeated;
    if (given.is_hidden !== undefined) data.isHidden = given.is_hidden;
    return this.store.vttCombatant.update({ where: { id: found.id }, data: { ...data, updatedById: this.world.owner } });
  }
}

/** A combatant in the server's CombatantModel shape. */
export const combatantOut = (one: CombatantRow) => ({
  id: one.id,
  encounter_id: one.encounterId,
  person_id: one.personId,
  scene_token_id: one.sceneTokenId,
  name: one.name,
  initiative: one.initiative,
  is_defeated: one.isDefeated,
  is_hidden: one.isHidden,
  hp: one.hp,
  hp_max: one.hpMax,
  disposition: one.disposition,
  hostile_to: one.hostileTo,
});

/** An encounter in the server's EncounterModel shape. */
export const encounterOut = (one: EncounterRow) => ({
  id: one.id,
  name: one.name,
  campaign_id: one.campaignId,
  scene_id: one.sceneId,
  status: one.status,
  round: one.round,
  current_combatant_id: one.currentCombatantId,
  last_hostile_round: one.lastHostileRound,
  created_at: one.createdAt.toISOString(),
  updated_at: one.updatedAt.toISOString(),
});
