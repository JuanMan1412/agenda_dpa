import { useRef, useState } from 'react';
import { toast } from 'sonner';
import { cargarManual, editarExpediente } from '../api/agenda';
import { errorMessage } from '../shared/helpers/expedientes';

function crearClaveIdempotencia() {
  const cryptoApi = globalThis.crypto;
  if (typeof cryptoApi?.randomUUID === 'function') return cryptoApi.randomUUID();

  // randomUUID solo está disponible en contextos seguros en algunos navegadores.
  if (typeof cryptoApi?.getRandomValues === 'function') {
    const bytes = cryptoApi.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }

  // La clave solo evita reintentos duplicados; no se usa como secreto ni autorización.
  return `registro-${Date.now()}-${Math.random().toString(36).slice(2)}`;
}

const letraValida = /^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{1,10}$/;

export default function AgendaForm({ onRegistroCreado, onCancel, registro }) {
  const [data, setData] = useState({ causante: registro?.causante || '', asunto: registro?.asunto || '', letra: registro?.letra || '' });
  const [errors, setErrors] = useState({});
  const [idempotencia] = useState(crearClaveIdempotencia);
  const [enviando, setEnviando] = useState(false);
  const pending = useRef(false);
  // El sistema de origen ya guardó el número completo: su letra no se modifica.
  const letraFija = Boolean(registro?.sistema_origen);

  function update(event) {
    const { name, value } = event.target;
    setData((current) => ({ ...current, [name]: value }));
    if (name === 'letra') {
      setErrors((current) => ({
        ...current,
        letra: !value.trim() ? 'La letra es obligatoria.' : !letraValida.test(value) ? 'Ingresá únicamente letras, sin espacios ni signos.' : '',
      }));
    }
  }

  async function submit(event) {
    event.preventDefault();
    const letra = data.letra.trim();
    if (!letraFija && !letra) { setErrors({ letra: 'La letra es obligatoria.' }); return; }
    if (!letraFija && !letraValida.test(letra)) { setErrors({ letra: 'Ingresá únicamente letras, sin espacios ni signos.' }); return; }
    setErrors({});
    if (pending.current) return;
    pending.current = true;
    setEnviando(true);
    try {
      const payload = letraFija ? { causante: data.causante, asunto: data.asunto } : { ...data, letra };
      const result = registro ? await editarExpediente(registro.id, payload) : await cargarManual(payload, idempotencia);
      if (registro) toast.success('Datos del expediente actualizados.');
      onRegistroCreado(result);
    } catch (requestError) {
      const fieldError = requestError?.response?.data?.letra;
      if (fieldError) setErrors((current) => ({ ...current, letra: Array.isArray(fieldError) ? fieldError.join(' ') : String(fieldError) }));
      toast.error(errorMessage(requestError));
    } finally {
      pending.current = false;
      setEnviando(false);
    }
  }

  return <form className="record-form" onSubmit={submit}>
    <label>Letra *<input name="letra" value={data.letra} onChange={update} disabled={letraFija} maxLength={10} aria-invalid={Boolean(errors.letra)} aria-describedby={errors.letra ? 'letra-error' : undefined} autoFocus={!letraFija} placeholder="Ej.: A, ED" /></label>
    {errors.letra && <span id="letra-error" className="field-error" role="alert">{errors.letra}</span>}
    <label>Causante (opcional)<input name="causante" value={data.causante} onChange={update} maxLength={255} placeholder="Persona, entidad u organismo" /></label>
    <label>Asunto (opcional)<textarea name="asunto" value={data.asunto} onChange={update} maxLength={5000} rows={4} placeholder="Descripción de la presentación" /></label>
    <p className="muted">{letraFija ? 'La letra no se puede cambiar porque el expediente lo reservó otro sistema.' : registro ? 'La numeración, el origen y la categoría se conservan.' : 'La fecha, la categoría y el número se asignan automáticamente.'}</p>
    <div className="dialog-actions">
      <button type="button" className="secondary" onClick={onCancel} disabled={enviando}>Cancelar</button>
      <button type="submit" className="primary" disabled={enviando}>{enviando ? 'Guardando…' : registro ? 'Guardar cambios' : 'Guardar registro'}</button>
    </div>
  </form>;
}
