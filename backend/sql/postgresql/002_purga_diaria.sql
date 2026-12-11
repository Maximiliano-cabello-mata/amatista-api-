-- Purga diaria en PostgreSQL (Supabase): el equivalente de AMATISTA_PURGAR y
-- del job AMATISTA_PURGA_DIARIA de sql/003_mantenimiento.sql.
--
-- Borra sesiones cerradas, vencidas o sin acceso en 90 días, y eventos de
-- aprendizaje de más de 400 días. Nunca toca usuarios, progreso, logros ni
-- contenido. Es lo mismo que hace POST /api/admin/mantenimiento/purgar.
-- Las fechas se guardan en UTC sin zona (modelos.ahora), igual que aquí.
--
-- Requiere 001_esquema.sql. Se aplica una vez; volver a aplicarlo reemplaza
-- la función y la programación sin duplicarlas.

create extension if not exists pg_cron;

create or replace function amatista.purgar(dias_sesiones integer default 90, dias_eventos integer default 400)
returns table (sesiones bigint, eventos bigint)
language plpgsql
set search_path = amatista
as $$
declare
  momento timestamp := now() at time zone 'utc';
begin
  if dias_sesiones is null or dias_sesiones < 1 or dias_eventos is null or dias_eventos < 1 then
    raise exception 'amatista.purgar: los días deben ser 1 o más.';
  end if;

  delete from amatista.sesiones
   where activa = 0
      or expira_en < momento
      or ultimo_acceso < momento - make_interval(days => dias_sesiones);
  get diagnostics sesiones = row_count;

  delete from amatista.eventos_aprendizaje
   where ocurrido_en < momento - make_interval(days => dias_eventos);
  get diagnostics eventos = row_count;

  raise log 'Purga Amatista: % sesiones y % eventos borrados', sesiones, eventos;
  return next;
end;
$$;

revoke all on function amatista.purgar(integer, integer) from public, anon, authenticated;

-- Todos los días a las 09:15 UTC, como el job de Oracle.
select cron.schedule('amatista-purga-diaria', '15 9 * * *', $$select amatista.purgar()$$);
