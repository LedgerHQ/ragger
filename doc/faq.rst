Frequently Asked Questions
==========================

.. contents::
  :local:
  :backlinks: none

Installation / integration
--------------------------

Why all my tests are raising a ``ConnectionError`` when using SpeculosBackend?
++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++

This indicates that :term:`Speculos` could not reach its server, generally
because the emulator could not be started.

With verbose options, you should be able to find in the logs the Speculos
command line, which should look like:

.. code-block:: bash

  /usr/bin/python3 -m speculos --display headless --api-port 5000 --apdu-port 5001 /<absolute_path>/<application_name>.elf

Try and launch this command line by itself to try and see the original error. It
could be that:

- the application ELF file does not exists
- the device model or the API level of the application is not supported by the
  installed Speculos version
- the application is built from the SDK master branch, and its API level must be
  given with ``--api-level``
- Speculos is already started elsewhere, and the network port are not available
- Speculos is not installed
- ``qemu-arm-static`` (used by Speculos under the hook) is not installed

...and if I'm getting a ``NotADirectoryError``?
+++++++++++++++++++++++++++++++++++++++++++++++

This is a rare case that can occur if the user's ``$PATH`` contains
dubiously-formed directories. (Re-)Installing ``qemu-arm-static`` (see
:ref:`here <Installation-Apt>`) seems to solve the issue.

Architecture / code
-------------------

Can I control how the backend behaves when receiving a response from the application?
+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++

Backends can be instantiated with a
:py:class:`RaisePolicy <ragger.backend.interface.RaisePolicy>`, which controls
how a backend should react when receiving a response from the
:term:`application` it is communicating with.

By default, this policy is ``RaisePolicy.RAISE_ALL_BUT_0x9000``, which means the
backend will raise an :py:class:`ExceptionRAPDU <ragger.error.ExceptionRAPDU>`
if the :term:`APDU` returned by the :term:`application` does not end with
``b'0x9000'``, else returns a :py:class:`RAPDU <ragger.utils.structs.RAPDU>`
instance. This behavior can be change with the three other options:

- ``RaisePolicy.RAISE_NOTHING``, where the backend will never raise, and always
  returns a proper :py:class:`RAPDU <ragger.utils.structs.RAPDU>`.
- ``RaisePolicy.RAISE_ALL``, where the backend will always raise a
  :py:class:`ExceptionAPDU <ragger.error.ExceptionRAPDU>`, whatever the status.
- ``RaisePolicy.RAISE_CUSTOM``, where the backend will raise a
  :py:class:`ExceptionAPDU <ragger.error.ExceptionRAPDU>`, for :term:`APDU` ending with
  status defined in ``whitelisted_status``.

From that, every higher-level error management can be performed on top of
``Ragger``.

Why does my navigation randomly catch an intermediate screen?
+++++++++++++++++++++++++++++++++++++++++++++++++++++++++++++

After each instruction, ``Ragger`` waits for the screen to change. Some actions
trigger several changes in a row, for instance writing a word on a keyboard, or
selecting an item in a list. Depending on the speed of the host, the first change
can be an intermediate screen.

When comparing :term:`golden snapshots <Golden snapshot>` with the
:py:class:`SpeculosBackend <ragger.backend.SpeculosBackend>`, the expected screen
is awaited for up to 2 seconds. In the other cases, an intermediate screen can
still be caught:

- without snapshot comparison (``navigate``), the next instruction can be played
  too early,
- with ``--golden_run``, the intermediate screen can be recorded: always review
  the generated snapshots.

Rather than adding arbitrary ``sleep``, wait for a text of the expected screen,
with the ``NavInsID.WAIT_FOR_TEXT_ON_SCREEN`` instruction or the
``navigate_until_text`` and ``navigate_until_text_and_compare`` methods.
