const API = 'http://localhost:8000';
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

document.addEventListener('DOMContentLoaded', () => {
  const form = document.getElementById('registro-form');
  const resultado = document.getElementById('registro-resultado');
  const boton = document.getElementById('reg-submit');

  const aviso = (tipo, texto) => {
    resultado.innerHTML = `<div class="alert alert-${tipo}">${esc(texto)}</div>`;
  };

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const nombre = document.getElementById('reg-nombre').value.trim();
    const email = document.getElementById('reg-email').value.trim();
    const password = document.getElementById('reg-password').value;
    const password2 = document.getElementById('reg-password2').value;

    if (nombre.length < 2) return aviso('danger', 'El nombre debe tener al menos 2 caracteres.');
    if (!email.includes('@') || !email.includes('.')) return aviso('danger', 'Ingresa un correo electrónico válido.');
    if (password.length < 6) return aviso('danger', 'La contraseña debe tener al menos 6 caracteres.');
    if (password !== password2) return aviso('danger', 'Las contraseñas no coinciden.');

    boton.disabled = true;
    boton.textContent = 'Creando cuenta...';
    try {
      const res = await fetch(`${API}/api/register`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ nombre, email, password })
      });
      const data = await res.json().catch(() => ({}));

      // Solo se informa éxito si el servidor confirmó la creación (201)
      if (res.status !== 201) {
        const detalle = typeof data.detail === 'string' ? data.detail : `Error ${res.status}`;
        throw new Error(detalle);
      }

      form.reset();
      resultado.innerHTML = `
        <div class="alert alert-success">
          <strong>¡Cuenta creada!</strong> ${esc(data.mensaje || '')}
          <div class="mt-2"><a href="index.html" class="btn btn-success btn-sm">Ir al inicio para iniciar sesión</a></div>
        </div>`;
    } catch (error) {
      aviso('danger', `No se pudo crear la cuenta: ${error.message}`);
    } finally {
      boton.disabled = false;
      boton.textContent = 'Crear cuenta';
    }
  });
});