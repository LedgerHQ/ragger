Code documentation
==================

.. contents::
  :local:
  :backlinks: none


``ragger.address_book``
-----------------------

Generic helper for the SDK Address Book feature: each sub-command serializes
itself into a TLV payload and builds its own APDUs via ``get_chunks()``.

.. automodule:: ragger.address_book.address_book
   :members:
   :show-inheritance:

``ragger.transaction_check``
----------------------------

Generic helper for the SDK Transaction Check feature: the descriptor serializes
itself into a signed TLV payload and builds its own APDUs via ``get_chunks()``.

.. automodule:: ragger.transaction_check.transaction_check
   :members:
   :show-inheritance:

``ragger.backend``
------------------

``ragger.backend.interface``
++++++++++++++++++++++++++++

Interface contract
''''''''''''''''''

The contract a backend must respect:

.. autoclass:: ragger.backend.BackendInterface
   :members:

Response management policy
''''''''''''''''''''''''''

To change the behavior of the backend on :term:`response APDU <RAPDU>`, one can
tinker with the ``RaisePolicy``:

.. autoclass:: ragger.backend.interface.RaisePolicy
   :members:
   :undoc-members:

Concrete backends
+++++++++++++++++

Speculos backend (emulator)
'''''''''''''''''''''''''''

.. autoclass:: ragger.backend.SpeculosBackend
   :members:

Physical backends
'''''''''''''''''

.. autoclass:: ragger.backend.LedgerCommBackend
   :members:

.. autoclass:: ragger.backend.LedgerWalletBackend
   :members:

``ragger.error``
----------------

.. autoclass:: ragger.error.ExceptionRAPDU


``ragger.firmware``
-------------------

Most ``Ragger`` high-level class needs to know which :term:`Firmware` they
should expect. This is declared with this class:

.. autoclass:: ragger.firmware.Firmware
   :members:
   :show-inheritance:

   .. autoattribute:: NANOS

   .. autoattribute:: NANOSP

   .. autoattribute:: NANOX

   .. autoattribute:: STAX

   .. autoattribute:: FLEX

   .. autoattribute:: APEX_P

   .. autoattribute:: APEX_M

``ragger.firmware.touch``
+++++++++++++++++++++++++

``ragger.firmware.touch.screen``
''''''''''''''''''''''''''''''''

.. automodule:: ragger.firmware.touch.screen
   :members:

``ragger.firmware.touch.layouts``
'''''''''''''''''''''''''''''''''

.. automodule:: ragger.firmware.touch.layouts
   :members:
   :undoc-members:

``ragger.firmware.touch.use_cases``
'''''''''''''''''''''''''''''''''''

.. automodule:: ragger.firmware.touch.use_cases
   :members:
   :undoc-members:

``ragger.gating``
-----------------

Generic helper for the SDK Gating feature: a descriptor serializes itself into
a TLV payload and builds its own APDUs via ``get_chunks()``.

.. automodule:: ragger.gating.gating
   :members:
   :show-inheritance:

``ragger.navigator``
--------------------

Interface and instructions
++++++++++++++++++++++++++

.. automodule:: ragger.navigator.navigator
   :members:
   :undoc-members:

``ragger.pki``
--------------

Helper to sign payloads and onboard a PKI certificate on a device, acting as a
Trust Services signing partner.

.. autoclass:: ragger.pki.SigningPartner
   :members:

.. autoclass:: ragger.pki.CertificatePubKeyUsage
   :members:
   :undoc-members:

``ragger.tlv``
--------------

Generic TLV serialization primitives and the Trust Services tag/enum registry.

``ragger.tlv.serializable``
+++++++++++++++++++++++++++

.. automodule:: ragger.tlv.serializable
   :members:

``ragger.tlv.common_tags``
++++++++++++++++++++++++++

.. automodule:: ragger.tlv.common_tags
   :members:
   :undoc-members:

``ragger.tlv.feature_tags``
+++++++++++++++++++++++++++

.. automodule:: ragger.tlv.feature_tags
   :members:
   :undoc-members:

``ragger.tlv.enums``
++++++++++++++++++++

.. automodule:: ragger.tlv.enums
   :members:
   :undoc-members:

``ragger.utils``
----------------

``ragger.utils.structs``
++++++++++++++++++++++++

.. autoclass:: ragger.utils.structs.RAPDU

``ragger.utils.misc``
+++++++++++++++++++++

.. autofunction:: ragger.utils.misc.find_application

.. autofunction:: ragger.utils.misc.find_library_application

``ragger.utils.coverage``
+++++++++++++++++++++++++

.. automodule:: ragger.utils.coverage
   :members: enable, to_lcov, to_html, finalize
