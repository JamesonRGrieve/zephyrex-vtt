// SPDX-License-Identifier: AGPL-3.0-or-later
'use client';
/**
 * The GM's stamp states beside a scene: each stamp whose art names states (a table that can be
 * overturned, a door that can be broken) or that is hidden or gone, with its state to pick and a
 * Hide or Show button. The server's list (`/scene/{id}/stamps`, gone ones too, which the map leaves
 * out) and its change route; the map redraws itself from the scene's room, and the list reads again
 * whenever the view does.
 */
import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { useClient, writeProblem } from 'zephyrex';
import { Button } from 'zephyrex/ui/button';
import { z } from 'zod';
import type { SceneViewData } from './schemas';

const stampSchema = z.object({
  id: z.string(),
  key: z.string().nullish(),
  name: z.string().nullish(),
  state: z.string().nullish(),
  states: z.array(z.string()).default([]),
  gone: z.boolean().default(false),
  is_hidden: z.boolean().default(false),
});
const stampsSchema = z.object({ stamps: z.array(stampSchema) });
export type StampState = z.infer<typeof stampSchema>;

export interface StampControlsProps {
  view: SceneViewData;
}

/** "overturned" → "Overturned". */
function label(state: string): string {
  return state.charAt(0).toUpperCase() + state.slice(1).replace(/[_-]+/g, ' ');
}

export function StampControls({ view }: StampControlsProps): ReactNode {
  const client = useClient();
  const [stamps, setStamps] = useState<StampState[] | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async (): Promise<void> => {
    const answer = await client.post(`/v1/scene/${view.scene_id}/stamps`, { stamps: {} });
    setStamps(stampsSchema.parse(answer).stamps);
  }, [client, view.scene_id]);

  // Read again whenever the view is (the scene's room said something changed).
  useEffect(() => {
    const first = window.setTimeout(() => {
      load().catch(() => setProblem('The stamps didn’t load'));
    }, 0);
    return () => window.clearTimeout(first);
  }, [load, view]);

  const change = async (
    stamp: StampState,
    fields: { state?: string; is_hidden?: boolean },
    fallback: string,
  ): Promise<void> => {
    setBusy(true);
    const failed = await writeProblem(
      client.post(`/v1/scene/${view.scene_id}/stamp`, { stamp: { stamp: stamp.id, ...fields } }).then(load),
      fallback,
    );
    setProblem(failed);
    setBusy(false);
  };

  const shown = (stamps ?? []).filter((one) => one.states.length > 0 || one.is_hidden || one.gone);
  if (stamps !== null && shown.length === 0 && problem === null) return null;

  return (
    <section aria-label='Stamps' className='space-y-2 rounded-lg border p-3'>
      <h3 className='text-sm font-medium'>Stamps</h3>
      {stamps === null && problem === null && <p className='text-muted-foreground text-sm'>Loading the stamps…</p>}
      {shown.length > 0 && (
        <ul className='divide-y rounded-md border'>
          {shown.map((one) => {
            const name = one.name ?? 'Unnamed stamp';
            return (
              <li key={one.id} className='flex min-h-11 flex-wrap items-center justify-between gap-2 px-3 py-1'>
                <span className='min-w-0 flex-1'>
                  {name}
                  {one.gone ? <span className='text-muted-foreground text-xs'> (gone from the map)</span> : null}
                  {one.is_hidden ? <span className='text-muted-foreground text-xs'> (hidden from players)</span> : null}
                </span>
                {one.states.length > 0 && (
                  <select
                    aria-label={`${name}: state`}
                    value={one.state ?? ''}
                    disabled={busy}
                    onChange={(event) => void change(one, { state: event.target.value }, `${name} didn’t change`)}
                    className='border-input bg-background h-11 rounded-md border px-3'
                  >
                    <option value=''>As placed</option>
                    {one.states.map((state) => (
                      <option key={state} value={state}>
                        {label(state)}
                      </option>
                    ))}
                  </select>
                )}
                <Button
                  type='button'
                  variant='outline'
                  className='min-h-11'
                  disabled={busy}
                  aria-label={`${one.is_hidden ? 'Show' : 'Hide'} ${name}`}
                  onClick={() =>
                    void change(
                      one,
                      { is_hidden: !one.is_hidden },
                      one.is_hidden ? `${name} wasn’t shown` : `${name} wasn’t hidden`,
                    )
                  }
                >
                  {one.is_hidden ? 'Show' : 'Hide'}
                </Button>
              </li>
            );
          })}
        </ul>
      )}
      {problem !== null && (
        <p role='alert' className='text-destructive text-sm'>
          {problem}
        </p>
      )}
    </section>
  );
}
