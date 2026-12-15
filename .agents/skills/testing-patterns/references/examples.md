# Testing Patterns Examples

## Sumário

- [Limites e transições de estado](#limites-e-transi%C3%A7%C3%B5es-de-estado)
- [Falha externa e efeitos observáveis](#falha-externa-e-efeitos-observ%C3%A1veis)
- [Concorrência e idempotência](#concorr%C3%AAncia-e-idempot%C3%AAncia)
- [Controles positivos de isolamento](#controles-positivos-de-isolamento)

## Limites e transições de estado

Este cupom dá 15% a partir de 100, com teto de 50. O décimo uso é aceito e
muda o estado para `EXHAUSTED`. Parametrize resultados exatos e mantenha uma
fixture nova para cada transição.

### Implementação Concreta de Testes

```python
from decimal import Decimal

import pytest


def coupon_with(status=CouponStatus.ACTIVE, used_count=0):
    return Coupon(
        code='PROMO15',
        percentage=Decimal('0.15'),
        min_order_value=Decimal('100.00'),
        max_discount_amount=Decimal('50.00'),
        status=status,
        max_uses=10,
        used_count=used_count,
    )


def test_rejects_subtotal_below_minimum():
    with pytest.raises(MinimumOrderValueError, match=r'100[.]00'):
        calculate_discount(Decimal('99.99'), coupon_with())


@pytest.mark.parametrize(
    ('subtotal', 'expected'),
    [('100.00', '15.00'), ('100.01', '15.00'), ('1000.00', '50.00')],
)
def test_discount_at_minimum_and_ceiling(subtotal, expected):
    assert calculate_discount(Decimal(subtotal), coupon_with()) == Decimal(expected)


@pytest.mark.parametrize(
    ('prior_uses', 'expected_status'),
    [(8, CouponStatus.ACTIVE), (9, CouponStatus.EXHAUSTED)],
)
def test_coupon_lifecycle(prior_uses, expected_status):
    coupon = coupon_with(used_count=prior_uses)
    calculate_discount(Decimal('100.00'), coupon)
    assert (coupon.used_count, coupon.status) == (prior_uses + 1, expected_status)


@pytest.mark.parametrize(
    'status', [CouponStatus.DRAFT, CouponStatus.EXPIRED, CouponStatus.EXHAUSTED]
)
def test_rejects_inactive_coupon(status):
    coupon = coupon_with(status=status)
    with pytest.raises(CouponInactiveError) as error:
        calculate_discount(Decimal('100.00'), coupon)
    assert error.value.status == status
    assert coupon.used_count == 0
```

## Falha externa e efeitos observáveis

O serviço grava a situação do pedido e emite o evento após cobrar. Um timeout
faz duas novas tentativas antes de deixar o pagamento pendente. Substitua o
gateway e o broker. Leia o estado pelo repositório da fixture. Use o banco
real de teste quando o contrato depender de persistência ou rollback no banco.

### Implementação Concreta de Testes

```python
from decimal import Decimal
from unittest.mock import Mock

import pytest


@pytest.fixture
def fulfillment():
    orders = InMemoryOrderRepository()
    orders.create(id='ord_123', amount=Decimal('150.00'), status=OrderStatus.PENDING)
    payment = Mock()
    events = Mock()
    service = OrderFulfillmentService(
        order_repo=orders, payment_client=payment, event_bus=events
    )
    return service, orders, payment, events


def test_payment_persists_and_publishes(fulfillment):
    service, orders, payment, events = fulfillment
    payment.charge.return_value = {'transaction_id': 'tx_999'}

    service.fulfill_order('ord_123')

    order = orders.get_by_id('ord_123')
    assert (order.status, order.transaction_id) == (OrderStatus.PAID, 'tx_999')
    payment.charge.assert_called_once_with(
        order_id='ord_123', amount=Decimal('150.00')
    )
    events.publish.assert_called_once_with(
        topic='order.paid',
        payload={'order_id': 'ord_123', 'amount': '150.00', 'tx': 'tx_999'},
    )


def test_payment_timeout_leaves_order_pending_without_publishing(fulfillment):
    service, orders, payment, events = fulfillment
    payment.charge.side_effect = GatewayTimeoutException('Payment timed out')

    with pytest.raises(GatewayTimeoutException):
        service.fulfill_order('ord_123')

    assert payment.charge.call_count == 3
    order = orders.get_by_id('ord_123')
    assert order.status == OrderStatus.PAYMENT_PENDING
    assert order.transaction_id is None
    events.publish.assert_not_called()
```

## Concorrência e idempotência

Use uma sessão por worker e coordene o ponto que disputa o estado. No primeiro
teste, a barreira libera os saves reais após os dois workers lerem a mesma
versão. No segundo, o sinal confirma a reserva da chave antes de disparar a
segunda chamada. Verifique as esperas e leia o estado por uma sessão nova.
O código ilustra a coordenação em memória. Use o banco real de teste para
comprovar as garantias da engine.

### Implementação Concreta de Testes

```python
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier, Event

import pytest


def test_concurrent_debits_commit_only_once():
    db = DatabaseWalletRepository()
    db.create(id='wallet', balance=Decimal('100.00'), version_id=1)
    before_save = Barrier(2)

    def debit(key):
        session = db.create_session()
        snapshot = session.get_by_id('wallet')
        assert (snapshot.version_id, snapshot.balance) == (1, Decimal('100.00'))
        save = session.save

        def synchronized_save(wallet):
            before_save.wait(timeout=5)
            save(wallet)

        session.save = synchronized_save
        service = WalletService(wallet_repo=session)
        return service.debit('wallet', Decimal('80.00'), key)

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(debit, key) for key in ('first', 'second')]
        receipts = []
        conflicts = 0
        for future in futures:
            try:
                receipts.append(future.result(timeout=5))
            except ConcurrencyConflictError:
                conflicts += 1

    assert (len(receipts), conflicts) == (1, 1)
    wallet = db.get_by_id('wallet')
    assert (wallet.version_id, wallet.balance) == (2, Decimal('20.00'))


def test_concurrent_key_conflicts_and_replay_returns_the_original(monkeypatch):
    db = DatabaseWalletRepository()
    db.create(id='wallet', balance=Decimal('100.00'))
    keys = IdempotencyRepository()
    reservation_made = Event()
    allow_completion = Event()
    reserve = keys.reserve_or_get

    def pause_after_reservation(key):
        acquired, receipt = reserve(key)
        if acquired:
            reservation_made.set()
            assert allow_completion.wait(timeout=5), 'Timed out waiting for the duplicate'
        return acquired, receipt

    monkeypatch.setattr(keys, 'reserve_or_get', pause_after_reservation)

    def debit():
        service = WalletService(
            wallet_repo=db.create_session(), idempotency_repo=keys
        )
        return service.debit('wallet', Decimal('30.00'), 'same-key')

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(debit)
        try:
            assert reservation_made.wait(timeout=5), 'Timed out waiting for the key'
            duplicate = executor.submit(debit)
            with pytest.raises(DuplicateIdempotencyKeyError):
                duplicate.result(timeout=5)
        finally:
            allow_completion.set()
        receipt = first.result(timeout=5)

    assert db.get_by_id('wallet').balance == Decimal('70.00')
    assert debit().transaction_id == receipt.transaction_id
    assert db.get_by_id('wallet').balance == Decimal('70.00')
```

## Controles positivos de isolamento

Crie duas identidades de teste e prove que cada uma lê seu próprio recurso.
Valide as negativas com a policy real e os códigos do contrato do projeto.
Este exemplo prevê 404 para objeto de outro tenant no workspace do solicitante
e 403 para rota de outro workspace. Use asserções próprias para credenciais
ausentes ou expiradas.

### Implementação Concreta de Testes

```python
from decimal import Decimal
from itertools import permutations

import pytest
from httpx import AsyncClient


def invoice_path(workspace_id, invoice_id):
    return f'/api/v1/workspaces/{workspace_id}/invoices/{invoice_id}'


@pytest.mark.asyncio
async def test_tenant_isolation_preserves_valid_owner_access(
    test_client: AsyncClient,
    workspace_repo: WorkspaceRepository,
    invoice_repo: InvoiceRepository,
):
    owners = []
    for name, amount in [('alpha', '1000.00'), ('beta', '250.00')]:
        workspace = workspace_repo.create(name=name)
        invoice = invoice_repo.create(
            workspace_id=workspace.id,
            amount=Decimal(amount),
            title=f'Private invoice for {name}',
        )
        owners.append((workspace, invoice, create_auth_headers(name, workspace.id)))

    for owner, other in permutations(owners, 2):
        workspace, invoice, owner_headers = owner
        other_workspace, _, other_headers = other
        allowed_path = invoice_path(workspace.id, invoice.id)
        allowed = await test_client.get(allowed_path, headers=owner_headers)
        assert allowed.status_code == 200
        assert allowed.json()['id'] == invoice.id
        assert allowed.json()['amount'] == str(invoice.amount)

        for path, expected_code in [
            (invoice_path(other_workspace.id, invoice.id), 404),
            (allowed_path, 403),
        ]:
            rejected = await test_client.get(path, headers=other_headers)
            assert rejected.status_code == expected_code
            for value in (invoice.id, invoice.title, str(invoice.amount)):
                assert value not in rejected.text
                assert all(value not in header for header in rejected.headers.values())
            assert 'x-resource-id' not in rejected.headers
            assert 'location' not in rejected.headers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ('headers', 'expected_error'),
    [({}, 'unauthorized'), (create_expired_auth_headers('expired'), 'token_expired')],
)
async def test_missing_or_expired_credentials(
    test_client: AsyncClient, headers, expected_error
):
    response = await test_client.get(invoice_path('ws_any', 'any'), headers=headers)
    assert response.status_code == 401
    assert response.json()['error'] == expected_error
```
