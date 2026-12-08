// SPDX-License-Identifier: AGPL-3.0-or-later
'use client';
/**
 * The map at a scope (operator, 2026-11-24: "It also needs a scope-out mode that shows, for example,
 * the town instead of the house, with a group token for each group of notable NPCs if multiple
 * occupy the same building"). The server's scene_scope decides everything shown: the place, its
 * parent (Scope out) and path, its map art or a labelled placeholder (never a bare grid), a group
 * token per place inside it that NPCs are in, and the party as its own group. Tapping a group lists
 * who is there; a name opens their record (onOpenRecord), and Go inside scopes into the place.
 * Back in returns down the way the reader came. Live through the campaign's room.
 */
import { useRoom } from '@zephyrex/rooms';
import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent, type ReactNode } from 'react';
import { useClient } from 'zephyrex';
import { Button } from 'zephyrex/ui/button';
import { LoadProblem } from 'zephyrex/ui/load-problem';
import { SkeletonRows } from 'zephyrex/ui/skeleton';
import { z } from 'zod';
import { FIT, onBox, panBy, pinched, zoomAbout, type PanZoom } from './panzoom';
import { pictureUrl } from './pictures';

const personSchema = z.object({
  person_id: z.string(),
  name: z.string(),
  picture: z.string().nullish(),
  // Where the party last saw them, not where they are (operator, 2026-12-04): a cloudy border.
  last_known: z.boolean().default(false),
});
const placeSchema = z.object({
  id: z.string(),
  name: z.string(),
  kind: z.string().nullish(),
  picture: z.string().nullish(),
});
const scopeSchema = z.object({
  campaign_id: z.string(),
  location: placeSchema,
  scope: z.string().nullish(),
  parent: placeSchema.nullish(),
  path: z.array(placeSchema),
  background: z.object({ url: z.string().nullish(), scene_id: z.string().nullish(), label: z.string() }),
  markers: z.array(
    z.object({
      location_id: z.string(),
      name: z.string(),
      kind: z.string().nullish(),
      picture: z.string().nullish(),
      x: z.number(),
      y: z.number(),
      placed: z.boolean(),
      people: z.array(personSchema),
      count: z.number(),
      last_known: z.boolean().default(false),
    }),
  ),
  parties: z
    .array(z.object({ location_id: z.string(), x: z.number(), y: z.number(), people: z.array(personSchema) }))
    .default([]),
  here: z.array(personSchema).default([]),
});

export type ScopeData = z.infer<typeof scopeSchema>;
type ScopePerson = z.infer<typeof personSchema>;

export interface ScopeMapProps {
  campaignId: string;
  /** The place to open at; none is the current scene's, else the party's. */
  locationId?: string | null;
  /** A name in a group was tapped: open that person's record. */
  onOpenRecord?: (personId: string) => void;
  /** Play on this place's scene (shown when the place has one). */
  onOpenScene?: (sceneId: string) => void;
  /** As the party knows it, whoever reads (the campaign's GM at a PC's seat). */
  asPlayer?: boolean;
}

type Loaded = { state: 'loading' } | { state: 'failed'; error: Error } | { state: 'ready'; scope: ScopeData };
/** A group shown in the list under the map: a place's NPCs, or the party. */
type Open = { key: string; title: string; people: ScopePerson[]; placeId: string | null };

function initials(name: string): string {
  const words = name.trim().split(/\s+/).filter(Boolean);
  const first = words[0]?.[0] ?? '?';
  const last = words.length > 1 ? (words[words.length - 1]?.[0] ?? '') : '';
  return (first + last).toUpperCase();
}

// Last seen there, not known to be there now (operator, 2026-12-04: "a different cloudy token
// border"): a dashed, hazy ring and a faded face.
const CLOUDY = 'border-dashed border-muted-foreground opacity-75 shadow-[0_0_6px_3px_rgb(148_163_184/0.75)]';

function Portrait({ person, size }: { person: ScopePerson; size: 'small' | 'large' }): ReactNode {
  const box = `${size === 'small' ? 'size-8 text-[0.65rem]' : 'size-10 text-xs'} ${person.last_known ? CLOUDY : 'border-background'}`;
  if (person.picture) {
    return (
      // eslint-disable-next-line @next/next/no-img-element -- an embeddable package showing wiki picture links from any host, with no referrer (hosts refuse hotlinks that send one): next/image does neither
      <img
        src={person.picture}
        alt=''
        referrerPolicy='no-referrer'
        data-last-known={person.last_known || undefined}
        className={`${box} shrink-0 rounded-full border-2 object-cover`}
      />
    );
  }
  return (
    // The initials are drawn by CSS, not text: a face is decoration, so a group's name is only its
    // label (every accessible-name reader agrees; jsdom reads aria-hidden text that browsers skip).
    <span
      aria-hidden
      data-initials={initials(person.name)}
      data-last-known={person.last_known || undefined}
      className={`${box} bg-muted text-foreground flex shrink-0 items-center justify-center rounded-full border-2 font-semibold before:content-[attr(data-initials)]`}
    />
  );
}

/** One group on the map: up to three faces, the count, and the place's name under them. */
function GroupToken({
  label,
  people,
  x,
  y,
  party,
  below = false,
  free = false,
  open,
  onToggle,
}: {
  label: string;
  people: ScopePerson[];
  x: number;
  y: number;
  party: boolean;
  /** Stacked under the group of the same place (the party where NPCs are too), not on it. */
  below?: boolean;
  /** Zoomed in: where it falls, off the box's edge if so, not held inside it. */
  free?: boolean;
  open: boolean;
  onToggle: () => void;
}): ReactNode {
  const shown = people.slice(0, 3);
  const word = people.length === 1 ? 'person' : 'people';
  return (
    <button
      type='button'
      onClick={onToggle}
      aria-expanded={open}
      className='absolute flex min-h-11 min-w-11 -translate-x-1/2 -translate-y-1/2 flex-col items-center gap-1 focus-visible:outline-2'
      // Kept inside the map's edges, so a group near one isn't cut off.
      style={
        free
          ? { left: `${x * 100}%`, top: `calc(${y * 100}% + ${below ? '4.25rem' : '0rem'})` }
          : {
              left: `clamp(3rem, ${x * 100}%, calc(100% - 3rem))`,
              top: `clamp(2.5rem, calc(${y * 100}% + ${below ? '4.25rem' : '0rem'}), calc(100% - 2.5rem))`,
            }
      }
    >
      <span
        aria-hidden
        className={`flex rounded-full p-0.5 ${party ? 'bg-primary' : 'bg-card'} shadow ${open ? 'ring-ring ring-2' : ''}`}
      >
        {shown.map((one, index) => (
          <span key={one.person_id} className={index > 0 ? '-ms-3' : ''}>
            <Portrait person={one} size='small' />
          </span>
        ))}
        {people.length > shown.length && (
          <span
            data-more={`+${people.length - shown.length}`}
            className='bg-muted text-foreground -ms-3 flex size-8 items-center justify-center rounded-full border-2 text-xs font-semibold before:content-[attr(data-more)]'
          />
        )}
      </span>
      <span className='bg-card/90 text-foreground line-clamp-2 max-w-36 rounded px-1.5 py-0.5 text-center text-xs leading-tight font-medium shadow'>
        {label}
        <span className='text-muted-foreground'>, {people.length}</span>{' '}
        {/* The space is its own text node: a name drops a span's leading space. */}
        <span className='sr-only'>{word}</span>
      </span>
    </button>
  );
}

export function ScopeMap({ campaignId, locationId = null, onOpenRecord, onOpenScene, asPlayer = false }: ScopeMapProps): ReactNode {
  const client = useClient();
  // The way in: each scope the reader stepped out from, so Back in returns down it.
  const [trail, setTrail] = useState<(string | null)[]>([locationId]);
  const [data, setData] = useState<Loaded>({ state: 'loading' });
  const [open, setOpen] = useState<string | null>(null);
  // The map art's own shape, once it loads (16:10 until then, and for the placeholder).
  const [aspect, setAspect] = useState('16 / 10');
  // Pinch, drag and wheel zoom over the map (operator, 2026-12-04), as the scene canvas has.
  const [view, setView] = useState<PanZoom>(FIT);
  const box = useRef<HTMLDivElement>(null);
  const fingers = useRef(new Map<number, [number, number]>());
  const gesture = useRef<{ start: PanZoom; mid: [number, number]; spread: number } | null>(null);
  const dragged = useRef(false);
  const pressedAt = useRef<[number, number] | null>(null);
  const at = trail[trail.length - 1] ?? null;

  const read = useCallback(async (): Promise<void> => {
    try {
      const asked = { campaign_id: campaignId, location_id: at, ...(asPlayer ? { as_player: true } : {}) };
      const answer = await client.post('/v1/scene/scope', { scope: asked });
      const scope = scopeSchema.parse(answer);
      // An uploaded map or portrait is the API's: at the client's base, with the session cookie.
      const person = (one: ScopePerson): ScopePerson => ({ ...one, picture: pictureUrl(client, one.picture) });
      setData({
        state: 'ready',
        scope: {
          ...scope,
          background: { ...scope.background, url: pictureUrl(client, scope.background.url) },
          markers: scope.markers.map((one) => ({
            ...one,
            picture: pictureUrl(client, one.picture),
            people: one.people.map(person),
          })),
          parties: scope.parties.map((one) => ({ ...one, people: one.people.map(person) })),
          here: scope.here.map(person),
        },
      });
    } catch (error) {
      setData({ state: 'failed', error: error instanceof Error ? error : new Error(String(error)) });
    }
  }, [client, campaignId, at, asPlayer]);

  useEffect(() => {
    const first = window.setTimeout(() => void read(), 0);
    return () => window.clearTimeout(first);
  }, [read]);

  // The wheel zooms the map, not the page: a listener that may prevent the page's scroll.
  useEffect(() => {
    const element = box.current;
    if (!element) return undefined;
    const wheel = (event: WheelEvent): void => {
      const rect = element.getBoundingClientRect();
      if (rect.width <= 0 || rect.height <= 0) return;
      event.preventDefault();
      const factor = Math.exp(-event.deltaY / 400);
      setView((before) =>
        zoomAbout(before, factor, (event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height),
      );
    };
    element.addEventListener('wheel', wheel, { passive: false });
    return () => element.removeEventListener('wheel', wheel);
  });

  const room = useMemo(() => ({ type: 'campaign', id: campaignId }), [campaignId]);
  useRoom(room, () => void read(), { onReset: () => void read() });

  const go = (placeId: string): void => {
    setOpen(null);
    setView(FIT);
    setAspect('16 / 10');
    setData({ state: 'loading' });
    setTrail((before) => [...before, placeId]);
  };
  const back = (): void => {
    setOpen(null);
    setView(FIT);
    setAspect('16 / 10');
    setData({ state: 'loading' });
    setTrail((before) => before.slice(0, -1));
  };

  if (data.state === 'loading') return <SkeletonRows rows={4} label='Loading the map' />;
  if (data.state === 'failed') return <LoadProblem what='the map' error={data.error} onRetry={read} />;
  const scope = data.scope;
  const groups: Open[] = [
    ...scope.markers.map((one) => ({
      key: `place:${one.location_id}`,
      title: one.name,
      people: one.people,
      placeId: one.location_id,
    })),
    ...scope.parties.map((one) => ({
      key: `party:${one.location_id}`,
      title: 'The party',
      people: one.people,
      placeId: one.location_id === scope.location.id ? null : one.location_id,
    })),
  ];
  const shown = groups.find((one) => one.key === open) ?? null;
  // With no art, a spot is a place in the layout, not on a picture: kept in the part under the
  // place's name.
  const down = (y: number): number => (scope.background.url ? y : 0.38 + y * 0.56);
  const toggle = (key: string): void => setOpen((before) => (before === key ? null : key));
  const zoomed = view.zoom > 1.001;
  // A point of the box, in fractions of it.
  const fraction = (event: PointerEvent<HTMLDivElement>): [number, number] | null => {
    const rect = box.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return [(event.clientX - rect.left) / rect.width, (event.clientY - rect.top) / rect.height];
  };
  const twoFingers = (): { mid: [number, number]; spread: number } | null => {
    const [a, b] = [...fingers.current.values()];
    if (!a || !b) return null;
    return { mid: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], spread: Math.hypot(a[0] - b[0], a[1] - b[1]) };
  };
  const pointerDown = (event: PointerEvent<HTMLDivElement>): void => {
    const point = fraction(event);
    if (!point) return;
    fingers.current.set(event.pointerId, point);
    if (fingers.current.size === 1) {
      pressedAt.current = [event.clientX, event.clientY];
      dragged.current = false;
    }
    const pair = twoFingers();
    if (pair) gesture.current = { start: view, ...pair };
  };
  const pointerMove = (event: PointerEvent<HTMLDivElement>): void => {
    const before = fingers.current.get(event.pointerId);
    const now = fraction(event);
    if (!before || !now) return;
    fingers.current.set(event.pointerId, now);
    const pair = twoFingers();
    if (pair && gesture.current) {
      dragged.current = true;
      const { start, mid, spread } = gesture.current;
      setView(pinched(start, mid, spread, pair.mid, pair.spread));
      return;
    }
    if (!zoomed) return;
    // A drag, not a tap, once it has gone a few pixels: it pans, and lifting won't open a group.
    const pressed = pressedAt.current;
    if (!dragged.current && pressed && Math.hypot(event.clientX - pressed[0], event.clientY - pressed[1]) < 6) return;
    dragged.current = true;
    setView((last) => panBy(last, now[0] - before[0], now[1] - before[1]));
  };
  const pointerUp = (event: PointerEvent<HTMLDivElement>): void => {
    fingers.current.delete(event.pointerId);
    if (fingers.current.size < 2) gesture.current = null;
  };
  const spot = (x: number, y: number): [number, number] => onBox(view, x, down(y));

  return (
    <section aria-label={`Map of ${scope.location.name}`} className='space-y-2'>
      <div className='flex flex-wrap items-center gap-2'>
        <nav aria-label='Where' className='text-muted-foreground w-full text-sm'>
          {scope.path.map((one, index) => (
            <span key={one.id}>
              {index > 0 && <span aria-hidden> › </span>}
              {one.id === scope.location.id ? (
                <span aria-current='location' className='text-foreground font-medium'>
                  {one.name}
                </span>
              ) : (
                one.name
              )}
            </span>
          ))}
        </nav>
        <Button size='sm' variant='outline' onClick={back} disabled={trail.length < 2}>
          Back in
        </Button>
        <Button size='sm' variant='outline' onClick={() => scope.parent && go(scope.parent.id)} disabled={!scope.parent}>
          {scope.parent ? `Scope out to ${scope.parent.name}` : 'Scope out'}
        </Button>
        {scope.background.scene_id && onOpenScene && (
          <Button size='sm' onClick={() => onOpenScene(scope.background.scene_id ?? '')}>
            Play here
          </Button>
        )}
        {zoomed && (
          <Button size='sm' variant='outline' onClick={() => setView(FIT)}>
            Whole map
          </Button>
        )}
      </div>

      {/* Shaped like the art, so a marker's place (fractions of the map) is the building's on it. */}
      <div
        ref={box}
        className='bg-muted relative w-full touch-none overflow-hidden rounded-lg border select-none'
        style={{ aspectRatio: aspect }}
        onPointerDown={pointerDown}
        onPointerMove={pointerMove}
        onPointerUp={pointerUp}
        onPointerCancel={pointerUp}
        onClickCapture={(event) => {
          // The lift that ends a drag or a pinch isn't a tap on a group.
          if (dragged.current) {
            event.stopPropagation();
            event.preventDefault();
            dragged.current = false;
          }
        }}
      >
        <div
          className='absolute inset-0 origin-top-left'
          style={{ transform: `translate(${view.fx * 100}%, ${view.fy * 100}%) scale(${view.zoom})` }}
        >
          {scope.background.url ? (
            // eslint-disable-next-line @next/next/no-img-element -- scene art by link from any host (generated or the GM's), in an embeddable package: next/image can't load it
            <img
              referrerPolicy='no-referrer'
              src={scope.background.url}
              alt={`Map of ${scope.background.label}`}
              className='absolute inset-0 size-full'
              onLoad={(event) => {
                const { naturalWidth, naturalHeight } = event.currentTarget;
                if (naturalWidth > 0 && naturalHeight > 0) setAspect(`${naturalWidth} / ${naturalHeight}`);
              }}
            />
          ) : (
            // No map art yet: the place, named, never a bare grid.
            // Its name along the top, the groups below it (2026-12-02: the party sat on the title).
            <div className='absolute inset-x-0 top-0 flex flex-col items-center gap-1 px-6 pt-4 text-center'>
              <p className='text-foreground text-2xl font-semibold'>{scope.background.label}</p>
              {scope.scope && <p className='text-muted-foreground text-sm capitalize'>{scope.scope.replace(/_/g, ' ')}</p>}
              <p className='text-muted-foreground text-xs'>No map of this place yet</p>
            </div>
          )}
        </div>
        {scope.markers.map((one) => (
          <GroupToken
            key={one.location_id}
            label={one.name}
            people={one.people}
            x={spot(one.x, one.y)[0]}
            y={spot(one.x, one.y)[1]}
            free={zoomed}
            party={false}
            open={open === `place:${one.location_id}`}
            onToggle={() => toggle(`place:${one.location_id}`)}
          />
        ))}
        {scope.parties.map((one) => {
          // Where NPCs are in the same place, the party stacks under their group, at its spot.
          const shared = scope.markers.find((marker) => marker.location_id === one.location_id);
          return (
            <GroupToken
              key={one.location_id}
              label='The party'
              people={one.people}
              x={spot(shared ? shared.x : one.x, shared ? shared.y : one.y)[0]}
              y={spot(shared ? shared.x : one.x, shared ? shared.y : one.y)[1]}
              free={zoomed}
              below={Boolean(shared)}
              party
              open={open === `party:${one.location_id}`}
              onToggle={() => toggle(`party:${one.location_id}`)}
            />
          );
        })}
      </div>

      {shown && (
        <div role='region' aria-label={`Who is at ${shown.title}`} className='bg-card rounded-lg border p-3'>
          <div className='mb-2 flex items-center justify-between gap-2'>
            <p className='font-medium'>{shown.title}</p>
            {shown.placeId && (
              <Button size='sm' variant='outline' onClick={() => go(shown.placeId ?? '')}>
                Go inside
              </Button>
            )}
          </div>
          <ul className='space-y-1'>
            {shown.people.map((one) => (
              <li key={one.person_id}>
                <button
                  type='button'
                  onClick={() => onOpenRecord?.(one.person_id)}
                  // Named outright: a flex row's items run together when read out ("womanlast seen here").
                  aria-label={one.last_known ? `${one.name}, last seen here` : undefined}
                  className='hover:bg-accent flex min-h-11 w-full items-center gap-2 rounded px-1 text-start'
                >
                  <Portrait person={one} size='large' />
                  <span>{one.name}</span>
                  {one.last_known && <span className='text-muted-foreground text-xs'>last seen here</span>}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {scope.here.length > 0 && (
        <div className='text-sm'>
          <p className='text-muted-foreground'>Also here, in {scope.location.name}:</p>
          <ul className='flex flex-wrap gap-1'>
            {scope.here.map((one) => (
              <li key={one.person_id}>
                <button
                  type='button'
                  onClick={() => onOpenRecord?.(one.person_id)}
                  className='hover:bg-accent flex min-h-11 items-center gap-2 rounded px-1'
                >
                  <Portrait person={one} size='small' />
                  <span>{one.name}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
      {scope.markers.length === 0 && scope.parties.length === 0 && scope.here.length === 0 && (
        <p className='text-muted-foreground text-sm'>No one the story follows is here.</p>
      )}
    </section>
  );
}
