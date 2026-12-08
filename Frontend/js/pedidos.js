// Escapa texto antes de insertarlo como HTML (los nombres vienen del servidor)
const esc = (v) => String(v).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

document.addEventListener('DOMContentLoaded', async () => {
  const container = document.getElementById('pedidos-container');
  const token = localStorage.getItem('dulceHogarToken');
  const email = localStorage.getItem('dulceHogarEmail');
  const rol = localStorage.getItem('dulceHogarRol');
  const userGreeting = document.getElementById('user-greeting');

  if (!token || !email) {
    container.innerHTML = '<div class="alert alert-danger">Debes iniciar sesión para ver tus pedidos.</div>';
    setTimeout(() => window.location.href = 'index.html', 2000);
    return;
  }

  userGreeting.textContent = `Hola, ${email.split('@')[0]} (${rol})`;

  // Botón de Logout (revocación de token)
  document.getElementById('btn-logout').addEventListener('click', async () => {
    try {
      await fetch('http://localhost:8000/api/logout', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token })
      });
    } catch (e) {
      console.log('Error al cerrar sesión en el servidor', e);
    }
    localStorage.clear(); // Borra token, email y rol del navegador
    window.location.href = 'index.html';
  });

  try {
    // Consulta GraphQL: agrega Orders (pedido e ítems) + Inventory (stock actual de cada producto)
    const query = `
      query($email: String!) {
        getPedidosCliente(email: $email) {
          id
          total
          estado
          items { id nombre precio }
          productos_detallados { id stock }
        }
      }
    `;

    const res = await fetch('http://localhost:8000/graphql', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${token}`
      },
      body: JSON.stringify({ query, variables: { email } })
    });

    // Sesión expirada o revocada (401)
    if (res.status === 401 || res.status === 403) {
      localStorage.clear();
      window.location.href = 'index.html';
      return;
    }

    const data = await res.json();
    const pedidos = data.data && data.data.getPedidosCliente;

    if (!pedidos) {
      throw new Error((data.errors && data.errors[0].message) || 'Respuesta inesperada del servidor');
    }

    // Error parcial: se muestran los pedidos, pero se avisa que el detalle de inventario está incompleto
    if (data.errors) {
      const aviso = document.createElement('div');
      aviso.className = 'alert alert-warning';
      aviso.textContent = `Información incompleta: ${data.errors[0].message}`;
      container.parentElement.insertBefore(aviso, container);
    }

    if (pedidos.length === 0) {
      container.innerHTML = '<div class="alert alert-info">Aún no tienes pedidos registrados.</div>';
      return;
    }

    pedidos.forEach(pedido => {
      const stockPorId = {};
      (pedido.productos_detallados || []).forEach(p => { stockPorId[p.id] = p.stock; });
      const div = document.createElement('div');
      div.className = 'col-md-6 mb-4';
      div.innerHTML = `
        <div class="card shadow-sm border-0">
          <div class="card-header bg-warning text-dark fw-bold">
            Pedido #${esc(pedido.id.slice(-6))} - ${esc(pedido.estado.toUpperCase())}
          </div>
          <div class="card-body">
            <ul class="list-group mb-3">
              ${pedido.items.map(item => `
                <li class="list-group-item d-flex justify-content-between align-items-center">
                  <span>${esc(item.nombre)}
                    <small class="text-muted">${stockPorId[item.id] !== undefined ? `(stock actual: ${esc(stockPorId[item.id])})` : '(stock no disponible)'}</small>
                  </span>
                  <span class="badge bg-secondary">$${item.precio.toLocaleString('es-CL')}</span>
                </li>`).join('')}
            </ul>
            <h5 class="text-end">Total: $${pedido.total.toLocaleString('es-CL')}</h5>
          </div>
        </div>
      `;
      container.appendChild(div);
    });

  } catch (error) {
    container.innerHTML = `<div class="alert alert-danger">Error al cargar pedidos: ${esc(error.message)}</div>`;
  }
});