#include "Global.h"

// Windows compilers perform an optimization trick known as "folding".
// If a function produces the same assembly code and is only called via a vtable,
// then the compiler can strip away all except one of those functions and simply
// make the vtable entries point at the same address.
// These were redeclared to replace the vtable entries to allow for individual hooks.
#if defined(_WIN32) && FTL_VERSION_NUM >= 10612

void CEvent::OnInputFocus() {}
void CEvent::OnInputBlur() {}
void CEvent::OnKeyDown(SDLKey key) {}
void CEvent::OnKeyUp(SDLKey key) {}
void CEvent::OnLButtonDown(int mX, int mY) {}
void CEvent::OnLButtonUp(int mX, int mY) {}
void CEvent::OnRButtonDown(int mX, int mY) {}
void CEvent::OnRButtonUp(int mX, int mY) {}
void CEvent::OnMButtonDown(int mX, int mY) {}
void CEvent::OnTouchMove(int id, int x, int y, int initialX, int initialY) {}
void CEvent::OnTouchUp(int id, int x, int y, int initialX, int initialY) {}

void CApp::OnTouchMove(int id, int x, int y, int initialX, int initialY) {}
void CApp::OnTouchUp(int id, int x, int y, int initialX, int initialY) {}

void EquipmentBox::RemoveItem()
{
    item = EquipmentBoxItem();
}

bool CrewMember::NeedsIntruderSlot()
{
    return bMindControlled ? currentShipId == iShipId : currentShipId != iShipId;
}

bool ArmamentBox::OffButtonActivated()
{
    return false;
}

void ShipSystem::Jump()
{
    bUnderAttack = false;
    SetHackingLevel(0);
}

void Shields::Jump()
{
    ShipSystem::Jump();
    shieldHits.clear();
    shieldsDown.current_time = std::min(shieldsDown.time, 100.0f);
    shields.power.super.first = _shipObj.HasEquipment("ENERGY_SHIELD") ? shields.power.super.second : 0;
}

void HackingSystem::Jump()
{
    ShipSystem::Jump();
    StopHacking();
    LockSystem(0);
}

void MindSystem::Jump()
{
    ShipSystem::Jump();
    ReleaseCrew();
    LockSystem(0);
}

void TeleportSystem::Jump()
{
    ShipSystem::Jump();
    chargeLevel = 0.0f;
}

void DroneSystem::Restart()
{
    ShipSystem::Restart();
    ShipSystem::Jump();
    Jump();
    drone_count = 0;
    drones.clear();
}

#endif
