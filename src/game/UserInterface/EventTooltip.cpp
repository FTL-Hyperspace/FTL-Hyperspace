#pragma once
#include "Global.h"
#include "EventTooltip.h"
#include "CustomWeapons.h"

static InfoBox* infoBox;
bool g_eventTooltips = true;

HOOK_METHOD(CommandGui, constructor, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> CommandGui::constructor -> Begin (EventTooltip.cpp)\n")
    super();
    // allocated once per game lifecycle
    infoBox = new InfoBox();
}

HOOK_METHOD(ChoiceBox, MouseMove, (int x, int y) -> void)
{
    LOG_HOOK("HOOK_METHOD -> ChoiceBox::MouseMove -> Begin (EventTooltip.cpp)\n")
    super(x,y);

    if (g_eventTooltips)
    {
        infoBox->Clear();

        if (potentialChoice != -1)
        {
            ResourceEvent& resource = choices.at(potentialChoice).rewards;

            if (resource.weapon != nullptr && !CustomWeaponManager::instance->GetWeaponDefinition(resource.weapon->name)->hideEventTooltip)
            {
                infoBox->SetBlueprint(resource.weapon, 0, true, 0);
            }
            else if (resource.drone != nullptr)
            {
                infoBox->SetBlueprint(resource.drone, 0, true, 0);
            }
            else if (resource.augment != nullptr)
            {
                infoBox->SetBlueprint(resource.augment);
            }
            else if (!resource.crewBlue.name.empty() && resource.removeItem.empty())
            {
                infoBox->SetBlueprint(&resource.crewBlue, 0, false);
            }
        }
    }
}

HOOK_METHOD(ChoiceBox, OnRender, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> ChoiceBox::OnRender -> Begin (EventTooltip.cpp)\n")
    super();

    if (g_eventTooltips)
    {
        CSurface::GL_PushMatrix();
        if (centered)
        {
            CSurface::GL_Translate(946, 73);
        }
        else
        {
            CSurface::GL_Translate(796, 73);
        }
        infoBox->OnRender();
        CSurface::GL_PopMatrix();
    }
}

HOOK_METHOD(ShipBuilder, Open, () -> void)
{
    LOG_HOOK("HOOK_METHOD -> ShipBuilder::Open -> Begin (EventTooltip.cpp)\n")
    // fix a bug where the infoBox keeps showing when returning to the hangar with the infoBox showing

    super();
    ::infoBox->Clear();
}
