#pragma once

#include "CoreMinimal.h"
#include "Kismet/BlueprintFunctionLibrary.h"
#include "TreeBridgeLibrary.generated.h"

class UBlueprint;

/**
 * TreeBridge v0.1 spike verbs.
 * Design rule: every verb asserts and reads back. A verb that cannot
 * verify its own work returns false with a report, never silent success.
 */
UCLASS()
class TREEBRIDGE_API UTreeBridgeLibrary : public UBlueprintFunctionLibrary
{
	GENERATED_BODY()

public:
	/**
	 * Safely add a member variable to a Blueprint and compile it.
	 * VarType: "int", "float", "bool", "string".
	 * This is the operation whose Python route (PinCategory "real") hard-crashed
	 * the editor three times in TreeWorld passes 8/8B. The C++ route below is
	 * the documented path (FBlueprintEditorUtils + Kismet compile + read-back).
	 * bOutOk is true only if the variable is found on the COMPILED class with
	 * the expected property type. OutReport carries the evidence either way.
	 * Signature shape (Pass 14): void + out-params, deliberately. A bool return
	 * + out-params makes UE's Python glue return the report string on success
	 * and None on ANY failure (out-params dropped) -- every failure became an
	 * indistinguishable None and the FAIL report never reached the caller.
	 * With void + outs, Python receives the (bOutOk, OutReport) tuple on
	 * EVERY path. That is the no-silent-failure contract, kept at the ABI.
	 */
	UFUNCTION(BlueprintCallable, Category = "TreeBridge")
	static void AddVariableToBlueprint(UBlueprint* Blueprint, FName VarName, const FString& VarType, bool& bOutOk, FString& OutReport);

	/** Read back the property class name of a variable on a Blueprint's compiled class ("" if absent). */
	UFUNCTION(BlueprintCallable, Category = "TreeBridge")
	static FString GetVariableType(UBlueprint* Blueprint, FName VarName);

	/**
	 * Add a component to a Blueprint's SimpleConstructionScript and compile it.
	 * ComponentClassPath: full class path, e.g. "/Script/Engine.StaticMeshComponent".
	 * ParentComponentName: the SCS variable name of the parent component, or
	 * NAME_None / "RootComponent" to attach at the SCS root.
	 * This is the operation whose Python route (SubobjectData add_new_subobject)
	 * silently produced components that never construct on BPs with damaged SCS
	 * trees (TreeWorld pass 7 stage 2) -- and, in pass 11, shuffled sibling
	 * template data when it did work. The C++ route adds the SCS node directly.
	 * bOutOk is true only if (a) the node is found in the SCS after compile with
	 * the expected class, AND (b) a spawn test in the editor world produces an
	 * instance whose component census contains the new component (the
	 * bOutConstructsInSpawn out-param). A verb that cannot verify reports
	 * bOutOk=false WITH its report -- see AddVariableToBlueprint for why this
	 * signature is void + out-params (Pass 14 wart fix: Python now receives
	 * the (bOutOk, bOutConstructsInSpawn, OutReport) tuple on every path,
	 * including the duplicate-name guard that used to surface as None).
	 */
	UFUNCTION(BlueprintCallable, Category = "TreeBridge")
	static void AddComponentToBlueprint(UBlueprint* Blueprint, const FString& ComponentClassPath, FName ComponentName, FName ParentComponentName, bool& bOutOk, bool& bOutConstructsInSpawn, FString& OutReport);
};
