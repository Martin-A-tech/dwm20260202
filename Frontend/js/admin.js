const API = 'http://localhost:8000';
const KEYS = ['dulceHogarToken', 'dulceHogarEmail', 'dulceHogarRol'];

const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const $ = (id) => document.getElementById(id);
const sesion = () => ({
  token: localStorage.getItem('dulceHogarToken'),
  email: localStorage.getItem('dulceHogarEmail'),
  rol: localStorage.getItem('dulceHogarRol'),
});
const limpiarSesion = () => KEYS.forEach(k => localStorage.removeItem(k)); // no toca el carrito

const aviso = (destino, tipo, texto) => {
  $(destino).innerHTML = `<div class="alert alert-${tipo}">${esc(texto)}</div>`;
};

async function detalleError(res) {
  try {
    const d = await res.json();
    if (typeof d.detail === 'string') return d.detail;
    if (Array.isArray(d.detail)) return d.detail.map(x => x.msg).join('; ');
  } catch (e) { /* sin JSON */ }
  return `Error ${res.status}`;
}

// Llamada autenticada al gateway. Con 401 la sesión se da por terminada.
async function api(path, opciones = {}) {
  const { token } = sesion();
  const res = await fetch(API + path, {
    ...opciones,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(opciones.headers || {}),
    },
  });
  if (res.status === 401) {
    limpiarSesion();
    render();
    throw new Error('Tu sesión expiró o fue cerrada. Inicia sesión nuevamente.');
  }
  return res;
}

function render() {
  const s = sesion();
  const esOperador = Boolean(s.token) && s.rol === 'operador';
  $('login-box').classList.toggle('d-none', esOperador);
  $('panel').classList.toggle('d-none', !esOperador);
  $('btn-logout').classList.toggle('d-none', !s.token);
  $('user-info').textContent = s.token ? `${s.email} (${s.rol || 'sin rol'})` : '';
  $('aviso-acceso').innerHTML = '';
  if (s.token && !esOperador) {
    aviso('aviso-acceso', 'warning', 'Tu sesión no tiene permisos de operador. Cierra sesión e ingresa con una cuenta de operador.');
  }
  if (esOperador) {
    cargarProductos();
    cargarMensajes();
  }
}

// ---------------- Acceso ----------------
$('admin-login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  try {
    const res = await fetch(`${API}/api/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: $('adm-email').value.trim(), password: $('adm-password').value }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Credenciales incorrectas');
    localStorage.setItem('dulceHogarToken', data.access_token);
    localStorage.setItem('dulceHogarEmail', $('adm-email').value.trim());
    localStorage.setItem('dulceHogarRol', data.rol || '');
    $('admin-login-form').reset();
    render();
  } catch (err) {
    aviso('aviso-acceso', 'danger', `No se pudo iniciar sesión: ${err.message}`);
  }
});

$('btn-logout').addEventListener('click', async () => {
  const { token } = sesion();
  try {
    await fetch(`${API}/api/logout`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    });
  } catch (e) { /* el cierre local se hace igual */ }
  limpiarSesion();
  render();
});

// ---------------- Productos ----------------
let productos = [];

async function cargarProductos() {
  try {
    const res = await fetch(`${API}/api/products`);
    if (!res.ok) throw new Error(await detalleError(res));
    productos = await res.json();
    $('tabla-productos').innerHTML = productos.map(p => `
      <tr>
        <td>${esc(p.nombre)}<br><small class="text-muted">${esc(p.img)}</small></td>
        <td>$${Number(p.precio).toLocaleString('es-CL')}</td>
        <td>${esc(p.stock)}</td>
        <td class="text-end">
          <button class="btn btn-sm btn-outline-primary" data-accion="editar" data-id="${esc(p.id)}">Editar</button>
          <button class="btn btn-sm btn-outline-danger" data-accion="eliminar" data-id="${esc(p.id)}">Eliminar</button>
        </td>
      </tr>`).join('') || '<tr><td colspan="4" class="text-muted">No hay productos.</td></tr>';
  } catch (err) {
    aviso('msg-prod', 'danger', `No se pudo cargar el catálogo: ${err.message}`);
  }
}

function formularioNuevo() {
  $('producto-form').reset();
  $('p-id').value = '';
  $('p-img').value = 'img/pan_amasado.jpg';
  $('form-titulo').textContent = 'Nuevo producto';
  $('p-guardar').textContent = 'Crear producto';
  $('p-cancelar').classList.add('d-none');
}

$('p-cancelar').addEventListener('click', formularioNuevo);

$('tabla-productos').addEventListener('click', async (e) => {
  const btn = e.target.closest('button[data-accion]');
  if (!btn) return;
  const p = productos.find(x => x.id === btn.dataset.id);
  if (!p) return;

  if (btn.dataset.accion === 'editar') {
    $('p-id').value = p.id;
    $('p-nombre').value = p.nombre;
    $('p-precio').value = p.precio;
    $('p-img').value = p.img;
    $('p-stock').value = p.stock;
    $('form-titulo').textContent = 'Editar producto';
    $('p-guardar').textContent = 'Guardar cambios';
    $('p-cancelar').classList.remove('d-none');
    return;
  }

  if (!confirm(`¿Eliminar "${p.nombre}"?`)) return;
  try {
    const res = await api(`/api/products/${encodeURIComponent(p.id)}`, { method: 'DELETE' });
    if (res.status !== 204) throw new Error(await detalleError(res));
    aviso('msg-prod', 'success', `Producto "${p.nombre}" eliminado.`);
    cargarProductos();
  } catch (err) {
    aviso('msg-prod', 'danger', `No se pudo eliminar: ${err.message}`);
  }
});

$('producto-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const id = $('p-id').value;
  const cuerpo = {
    nombre: $('p-nombre').value.trim(),
    precio: Number($('p-precio').value),
    img: $('p-img').value.trim(),
    stock: Number($('p-stock').value),   // siempre se envía: un PUT sin stock lo reiniciaría
  };
  if (cuerpo.nombre.length < 2) return aviso('msg-prod', 'danger', 'El nombre debe tener al menos 2 caracteres.');
  if (!Number.isInteger(cuerpo.precio) || cuerpo.precio < 1) return aviso('msg-prod', 'danger', 'El precio debe ser un entero mayor que 0.');
  if (!Number.isInteger(cuerpo.stock) || cuerpo.stock < 0) return aviso('msg-prod', 'danger', 'El stock debe ser un entero mayor o igual a 0.');
  if (!cuerpo.img) return aviso('msg-prod', 'danger', 'Indica la ruta de la imagen.');

  try {
    const res = await api(id ? `/api/products/${encodeURIComponent(id)}` : '/api/products', {
      method: id ? 'PUT' : 'POST',
      body: JSON.stringify(cuerpo),
    });
    if (!res.ok) throw new Error(await detalleError(res));
    aviso('msg-prod', 'success', id ? 'Producto actualizado.' : 'Producto creado.');
    formularioNuevo();
    cargarProductos();
  } catch (err) {
    aviso('msg-prod', 'danger', `No se pudo guardar: ${err.message}`);
  }
});

// ---------------- Mensajes de contacto ----------------
async function cargarMensajes() {
  try {
    const res = await api('/api/contact');
    if (!res.ok) throw new Error(await detalleError(res));
    const mensajes = await res.json();
    $('msg-contacto').innerHTML = '';
    $('tabla-mensajes').innerHTML = mensajes.map(m => `
      <tr>
        <td class="text-nowrap">${esc(m.fecha)}</td>
        <td>${esc(m.nombre)}</td>
        <td>${esc(m.email)}</td>
        <td>${esc(m.mensaje)}</td>
      </tr>`).join('') || '<tr><td colspan="4" class="text-muted">Aún no hay mensajes.</td></tr>';
  } catch (err) {
    aviso('msg-contacto', 'danger', `No se pudieron cargar los mensajes: ${err.message}`);
  }
}
$('btn-recargar-mensajes').addEventListener('click', cargarMensajes);

document.addEventListener('DOMContentLoaded', render);