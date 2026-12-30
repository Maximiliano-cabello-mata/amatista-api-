-- Cola de pedidos del diseñador 3D en PostgreSQL (Supabase), esquema privado "disenador".
-- La usa api/datos/disenador.py (solo con AMATISTA_DISENADOR=1). Aplicado el 30-dic-2026.
-- No toca el esquema "amatista": aquí no hay datos de alumnos.
--
-- Se puede volver a aplicar: no borra ni cambia lo que ya exista.
-- La API entra con el rol amatista_api: lee, agrega y modifica, pero no borra.

create schema if not exists disenador;
revoke all on schema disenador from public, anon, authenticated;
grant usage on schema disenador to amatista_api;

create table if not exists disenador.fichas (
  tipo text not null check (tipo in ('objeto', 'pieza')),
  id text not null,
  nombre text not null,
  estado text not null check (estado in ('aprobada', 'provisional', 'rechazada')),
  origen text not null,
  datos jsonb not null,
  huella text not null,
  creada timestamptz not null default now(),
  actualizada timestamptz not null default now(),
  primary key (tipo, id)
);

create table if not exists disenador.tandas (
  id text primary key,
  fecha date not null,
  titulo text not null,
  escala text not null,
  a_ciegas boolean not null,
  fuente text not null
);

create table if not exists disenador.votos (
  tanda text not null references disenador.tandas (id),
  clave text not null,
  valor text not null,
  objeto text,
  condicion text,
  nota text,
  votado timestamptz,
  datos jsonb not null,
  primary key (tanda, clave)
);

create table if not exists disenador.pedidos (
  id text primary key,
  usuario_id text not null,
  encargo text not null check (char_length(encargo) between 3 and 160),
  estado text not null default 'pendiente' check (estado in ('pendiente', 'en_curso', 'listo', 'fallido')),
  intentos integer not null default 0,
  creado timestamptz not null default now(),
  tomado timestamptz,
  terminado timestamptz,
  trabajador text,
  ficha_id text,
  origen text,
  resultado jsonb not null default '{}',
  motivo text
);
create index if not exists pedidos_cola on disenador.pedidos (estado, creado);

create table if not exists disenador.archivos (
  pedido_id text not null references disenador.pedidos (id),
  tipo text not null check (tipo in ('imagen', 'blend')),
  contenido bytea not null,
  creado timestamptz not null default now(),
  primary key (pedido_id, tipo)
);

do $$
declare tabla text;
begin
  foreach tabla in array array['fichas', 'tandas', 'votos', 'pedidos', 'archivos'] loop
    execute format('alter table disenador.%I enable row level security', tabla);
    execute format('grant select, insert, update on disenador.%I to amatista_api', tabla);
    if not exists (select 1 from pg_policies where schemaname = 'disenador' and tablename = tabla and policyname = 'api') then
      execute format('create policy api on disenador.%I for all to amatista_api using (true) with check (true)', tabla);
    end if;
  end loop;
end $$;
