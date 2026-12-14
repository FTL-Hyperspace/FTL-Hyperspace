#include "Global.h"
#include "helpers/DestroyObject.h"
#include "Projectile_Extend.h"
#include "CrewMember_Extend.h"
#include "luaInclude.h"

#include <algorithm>
#include <cstring>

// Aligning destructors =======

// Frees the Hyperspace extend of a projectile and sets its pointer to null.
static void free_projectile_extend(Projectile* projectile)
{
    Projectile_Extend* extend = PR_EX(projectile);

    if (extend == nullptr) return;

    HS_BREAK_TABLE(projectile)

    delete extend;

    std::memset(projectile->gap_ex_1, 0, sizeof(projectile->gap_ex_1));
    std::memset(projectile->gap_ex_2, 0, sizeof(projectile->gap_ex_2));
}

// Frees the Hyperspace extend of a crew animation and sets its pointer to null.
static void free_crew_animation_extend(CrewAnimation* animation)
{
    CrewAnimation_Extend* extend = CMA_EX(animation);

    if (extend == nullptr) return;

    delete extend;

    std::memset(animation->gap_ex_1, 0, sizeof(animation->gap_ex_1));
    std::memset(animation->gap_ex_2, 0, sizeof(animation->gap_ex_2));
}

HOOK_METHOD(CrewAnimation, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CrewAnimation::destructor -> Begin (Destructors.cpp)\n")

    free_crew_animation_extend(this);

    super();
}

// 32 bit linux not supported
#if !(defined(__linux__) && defined(__i386__))

HOOK_METHOD(Asteroid, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> Asteroid::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(BeamWeapon, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BeamWeapon::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(BombProjectile, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BombProjectile::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(Missile, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> Missile::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(PDSFire, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> PDSFire::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(LaserBlast, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> LaserBlast::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

// Only Mac
#ifdef __APPLE__
HOOK_METHOD(CrewLaser, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CrewLaser::destructor -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}
#endif

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here
#if defined(__linux__) && defined(__amd64__)
HOOK_METHOD(CrewAnimation, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CrewAnimation::destructor2 -> Begin (Destructors.cpp)\n")

    free_crew_animation_extend(this);

    super();
}
#endif

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here
HOOK_METHOD(LaserBlast, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> LaserBlast::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(Missile, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> Missile::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(PDSFire, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> PDSFire::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here. Linux 64 and Mac only
#if (defined(__linux__) && defined(__amd64__)) || defined(__APPLE__)
HOOK_METHOD(Asteroid, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> Asteroid::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}
#endif

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here. Linux 64 and Windows only
#if (defined(__linux__) && defined(__amd64__)) || defined(_WIN32)
HOOK_METHOD(BombProjectile, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BombProjectile::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}

HOOK_METHOD(BeamWeapon, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BeamWeapon::destructor2 -> Begin (Destructors.cpp)\n")

    free_projectile_extend(this);

    super();
}
#endif

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here. Linux 64 and Windows only
#if (defined(__linux__) && defined(__amd64__)) || defined(_WIN32)
HOOK_METHOD(RepairAnimation, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> RepairAnimation::destructor2 -> Begin (Destructors.cpp)\n")

    free_crew_animation_extend(this);

    super();
}
#endif

#endif

// Vanilla leak destructor fixes ==========

// Vanilla HackBox destructor never frees its buttons or the super shield warning
static void free_hack_box_owned_objects(HackBox* box)
{
    for (Button* button : box->buttons)
    {
        destroy_object(button);
    }

    box->buttons.clear();

    destroy_object(box->superShieldWarning);

    box->superShieldWarning = nullptr;
}

// Vanilla never destroys the line primitive of the dying crew warning, leaking a GPU buffer
static void free_clone_box_warning_lines(CloneBox* box)
{
    WarningWithLines* warning = static_cast<WarningWithLines*>(box->dyingCrewWarning);

    if (warning == nullptr) return;

    CSurface::GL_DestroyPrimitive(warning->linePrimitive);

    warning->linePrimitive = nullptr;
}

// A crew member on a ship is owned by that ship, so it must not be freed here
static bool is_crew_on_any_ship(CrewMember* crew)
{
    for (int shipId = 0; shipId < 2; ++shipId)
    {
        ShipManager* ship = G_->GetShipManager(shipId);

        if (ship == nullptr) continue;

        std::vector<CrewMember*>& crewList = ship->vCrewList;

        bool found = std::find(crewList.begin(), crewList.end(), crew) != crewList.end();

        if (found) return true;
    }

    return false;
}

// Removes the crew from the factory list first, so the list never keeps a freed pointer
static bool remove_from_crew_factory(CrewMember* crew)
{
    std::vector<CrewMember*>& crewMembers = G_->GetCrewFactory()->crewMembers;

    auto position = std::find(crewMembers.begin(), crewMembers.end(), crew);

    if (position == crewMembers.end()) return false;

    crewMembers.erase(position);

    return true;
}

// Vanilla leaks the boarder drone when the pod is destroyed before delivering it.
// The drone is in no ship and stays in the crew factory forever
static void free_undelivered_boarder_drone(BoarderPodDrone* pod)
{
    BoarderDrone* crew = pod->boarderDrone;

    if (crew == nullptr) return;

    if (pod->bDeliveredDrone) return;

    if (is_crew_on_any_ship(crew)) return;

    bool ownedByFactory = remove_from_crew_factory(crew);

    if (!ownedByFactory) return;

    destroy_object(crew);

    pod->boarderDrone = nullptr;
}

// destructor is the deleting destructor and destructor1 the plain one, both are hooked
// so the fix runs however the box is destroyed
#if !(defined(__linux__) && defined(__i386__))

HOOK_METHOD(HackBox, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> HackBox::destructor -> Begin (Destructors.cpp)\n")

    free_hack_box_owned_objects(this);

    super();
}

HOOK_METHOD(HackBox, destructor1, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> HackBox::destructor1 -> Begin (Destructors.cpp)\n")

    free_hack_box_owned_objects(this);

    super();
}

HOOK_METHOD(CloneBox, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CloneBox::destructor -> Begin (Destructors.cpp)\n")

    free_clone_box_warning_lines(this);

    super();
}

HOOK_METHOD(CloneBox, destructor1, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CloneBox::destructor1 -> Begin (Destructors.cpp)\n")

    free_clone_box_warning_lines(this);

    super();
}

HOOK_METHOD(BoarderPodDrone, destructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BoarderPodDrone::destructor -> Begin (Destructors.cpp)\n")

    free_undelivered_boarder_drone(this);

    super();
}

// delete calls destructor2, not destructor. destructor2 has its own copy of the
// destructor code, so the extend must also be freed here
HOOK_METHOD(BoarderPodDrone, destructor2, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> BoarderPodDrone::destructor2 -> Begin (Destructors.cpp)\n")

    free_undelivered_boarder_drone(this);

    super();
}

#endif
